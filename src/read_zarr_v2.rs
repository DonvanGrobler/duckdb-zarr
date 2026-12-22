//! Experimental native local/anonymous HTTP reader. Optional planning callback
//! observes predicates without accepting them; advisory pruning is off by default.
use crate::read_zarr::{bind_reader, init_reader, scan_reader, ReadZarrBind, ReadZarrInit};
use crate::selection::Selection;
use crate::zarr_reader::{
    bounds::RawBound,
    meta::open_store,
    sink::{ChunkSink, VectorSink},
    tree,
    types::{ColumnEncoding, ZarrDtype},
};
use libduckdb_sys::v2::*;
use std::ffi::c_void;
use std::ptr::null_mut;
use std::sync::Mutex;
use DUCKDB_V2_ERROR::{DUCKDB_V2_ERROR_API as API, DUCKDB_V2_ERROR_NONE as OK};
type Slot = *mut duckdb_v2_error_info_handle;
type Result<T> = std::result::Result<T, String>;

fn text(s: &str) -> duckdb_v2_str {
    duckdb_v2_str { ptr: s.as_ptr().cast(), len: s.len() as u64 }
}
macro_rules! check {
    ($call:expr) => { if ($call) != OK { return Err(String::new()); } };
}

unsafe fn guard(err: Slot, f: impl FnOnce() -> Result<()>) {
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(f));
    let msg = match result {
        Ok(Ok(())) => return,
        Ok(Err(msg)) if msg.is_empty() => return, // callback API already set an error.
        Ok(Err(msg)) => msg,
        Err(_) => "experimental read_zarr callback panicked".into(),
    };
    duckdb_v2_error_info_set_code(*err, API);
    duckdb_v2_error_info_set_text(*err, &text(&msg));
}

struct Value(duckdb_v2_value_handle);
impl Drop for Value {
    fn drop(&mut self) {
        if !self.0.is_null() { unsafe { duckdb_v2_value_destroy(&mut self.0); } }
    }
}
impl Value {
    unsafe fn present(self, err: Slot) -> Result<Option<Self>> {
        let mut is_null = false;
        check!(duckdb_v2_value_is_null(self.0, &mut is_null, err));
        Ok(if is_null { None } else { Some(self) })
    }

    unsafe fn string(&self, err: Slot) -> Result<String> {
        let mut out = text("");
        check!(duckdb_v2_value_get_varchar(self.0, &mut out, err));
        if out.len == 0 { return Ok(String::new()); }
        let bytes = std::slice::from_raw_parts(out.ptr.cast(), out.len as usize);
        std::str::from_utf8(bytes).map(str::to_owned).map_err(|e| e.to_string())
    }

    unsafe fn bool(&self, err: Slot) -> Result<bool> {
        let mut out = false;
        check!(duckdb_v2_value_get_bool(self.0, &mut out, err));
        Ok(out)
    }

    unsafe fn children(&self, err: Slot) -> Result<Vec<Option<Self>>> {
        let mut count = 0;
        check!(duckdb_v2_value_get_child_count(self.0, &mut count, err));
        (0..count).map(|i| {
            let mut value = Value(null_mut());
            check!(duckdb_v2_value_get_child(self.0, i, &mut value.0, err));
            value.present(err)
        }).collect()
    }
}
struct LogicalType(duckdb_v2_logical_type_handle);
impl Drop for LogicalType {
    fn drop(&mut self) {
        if !self.0.is_null() { unsafe { duckdb_v2_logical_type_destroy(&mut self.0); } }
    }
}

unsafe fn ty(f: duckdb_v2_factory_handle, name: &str, err: Slot) -> Result<LogicalType> {
    let mut t = LogicalType(null_mut());
    check!(duckdb_v2_factory_create_type_from_text(f, &text(name), &mut t.0, err));
    Ok(t)
}

fn output_type(dtype: &ZarrDtype, enc: &ColumnEncoding) -> String {
    use ZarrDtype::*;
    match enc {
        ColumnEncoding::Categorical(c) => match c.enum_members() {
            Some(members) => {
                let labels = members.iter().map(|m| format!("'{}'", m.replace('\'', "''")))
                    .collect::<Vec<_>>().join(",");
                format!("ENUM({labels})")
            }
            None => output_type(&c.values.dtype, &c.values.encoding),
        },
        ColumnEncoding::PackedInt { .. } => "DOUBLE".into(),
        ColumnEncoding::CfTime(_) => "TIMESTAMP".into(),
        ColumnEncoding::Plain => match dtype {
            Bool => "BOOLEAN", Int8 => "TINYINT", Int16 => "SMALLINT",
            Int32 => "INTEGER", Int64 => "BIGINT", UInt8 => "UTINYINT", UInt16 => "USMALLINT",
            UInt32 => "UINTEGER", UInt64 => "UBIGINT", Float32 => "FLOAT", Float64 => "DOUBLE",
            String => "VARCHAR",
        }.into(),
    }
}

unsafe fn arg(info: duckdb_v2_function_bind_info_handle, pos: u64, err: Slot) -> Result<Option<Value>> {
    let mut v = Value(null_mut());
    check!(duckdb_v2_function_bind_get_arg_value(info, pos, &mut v.0, err));
    v.present(err)
}

unsafe fn named(info: duckdb_v2_function_bind_info_handle, name: &str, err: Slot) -> Result<Option<Value>> {
    let (mut index, mut exists) = (0, false);
    check!(duckdb_v2_function_bind_get_arg_index(info, &text(name), &mut index, &mut exists, err));
    if exists { arg(info, index, err) } else { Ok(None) }
}

unsafe fn alias(info: duckdb_v2_function_bind_info_handle, name: &str, alias: &str, err: Slot) -> Result<Option<String>> {
    match (named(info, name, err)?, named(info, alias, err)?) {
        (Some(_), Some(_)) => Err(format!("use either {name}= or \"{alias}\"=, not both")),
        (value, other) => value.or(other).map(|v| v.string(err)).transpose(),
    }
}

unsafe fn bounds(v: Value, err: Slot) -> Result<Vec<RawBound>> {
    const USAGE: &str = "bounds must be a list of [dim, lo, hi] entries";
    v.children(err)?.into_iter().map(|entry| {
        let mut parts = entry.ok_or(USAGE)?.children(err)?.into_iter();
        if parts.len() != 3 { return Err(USAGE.into()); }
        let dim = parts.next().flatten().ok_or(USAGE)?.string(err)?;
        let mut ep = || parts.next().flatten().map(|v| v.string(err)).transpose();
        Ok(RawBound { dim, lo: ep()?, hi: ep()? })
    }).collect()
}

unsafe fn option(ctx: duckdb_v2_context_handle, name: &str, err: Slot) -> Result<Value> {
    let (mut config, mut scope) = (null_mut(), DUCKDB_V2_SETTING_SCOPE::DUCKDB_V2_SETTING_SCOPE_DEFAULT);
    let mut value = Value(null_mut());
    check!(duckdb_v2_context_get_config(ctx, &mut config, err));
    check!(duckdb_v2_config_get_option_value(config, &text(name), &mut value.0, &mut scope, err));
    Ok(value)
}

unsafe fn check_external_access(ctx: duckdb_v2_context_handle, err: Slot) -> Result<()> {
    if !option(ctx, "enable_external_access", err)?.bool(err)?
        || !option(ctx, "disabled_filesystems", err)?.string(err)?.is_empty()
    {
        return Err("experimental read_zarr requires unrestricted external access; use the standard V1 reader or a different storage configuration".into());
    }
    Ok(())
}

// A setting lookup alone is insufficient: this engine's disabled_filesystems
// getter can return an empty string after a file system has been disabled.
// Ask the callback-scoped DuckDB filesystem whether local metadata can be
// looked up. A missing file is harmless here; a permission error must propagate.
unsafe fn check_local_fs(ctx: duckdb_v2_context_handle, path: &str, err: Slot) -> Result<()> {
    let mut fs = null_mut();
    let mut exists = false;
    check!(duckdb_v2_context_get_file_system(ctx, &mut fs, err));
    let metadata = std::path::Path::new(path).join("zarr.json");
    check!(duckdb_v2_file_system_path_exists(fs, &text(&metadata.to_string_lossy()), &mut exists, err));
    Ok(())
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum PruningMode { Off, Chunk, Cell }

unsafe fn pruning_mode(info: duckdb_v2_function_bind_info_handle, err: Slot) -> Result<PruningMode> {
    let (mut index, mut exists) = (0, false);
    check!(duckdb_v2_function_bind_get_arg_index(info, &text("pruning"), &mut index, &mut exists, err));
    if !exists { return Ok(PruningMode::Off); }
    let value = arg(info, index, err)?.ok_or("pruning must not be NULL; use 'off', 'chunk', or 'cell'")?;
    match value.string(err)?.as_str() {
        "off" => Ok(PruningMode::Off),
        "chunk" => Ok(PruningMode::Chunk),
        "cell" => Ok(PruningMode::Cell),
        _ => Err("invalid pruning mode; expected exactly 'off', 'chunk', or 'cell' (case-sensitive)".into()),
    }
}

struct Bind {
    #[cfg(feature = "advisory-observer")]
    pruning: PruningMode,
    scan: ReadZarrBind,
    local_path: Option<String>,
    #[cfg(feature = "advisory-observer")]
    diagnostic_ordinals: std::sync::Mutex<Option<Vec<usize>>>,
    #[cfg(feature = "advisory-observer")]
    diagnostic_masks: std::sync::Mutex<Option<Vec<Option<Vec<bool>>>>>,
}

unsafe extern "C" fn drop_bind(ptr: *mut c_void) {
    drop(Box::from_raw(ptr.cast::<Bind>()));
}
unsafe extern "C" fn drop_init(ptr: *mut c_void) {
    drop(Box::from_raw(ptr.cast::<ReadZarrInit>()));
}

unsafe extern "C" fn bind(info: duckdb_v2_function_bind_info_handle,
                          out: duckdb_v2_table_function_bind_info_handle,
                          ctx: duckdb_v2_context_handle, err: Slot) {
    guard(err, || {
        check_external_access(ctx, err)?;
        let path = arg(info, 0, err)?.ok_or("Zarr path must not be NULL")?.string(err)?;
        let pruning = pruning_mode(info, err)?;
        #[cfg(not(feature = "advisory-observer"))]
        if pruning != PruningMode::Off {
            return Err("this build does not support experimental pruning".into());
        }
        let lower = path.to_ascii_lowercase();
        let http = lower.starts_with("http://") || lower.starts_with("https://");
        if path.contains("://") && !http {
            return Err("experimental read_zarr supports only local paths and anonymous HTTP(S); s3://, gs:// and az:// need the V1 reader".into());
        }
        // Exclude explicit HTTP credentials / signed requests. This lane does not
        // supply DuckDB secrets, headers, proxies or other HTTPFS configuration.
        if http && (path.contains('?') || path.contains('#') ||
            path.split_once("://").unwrap().1.split('/').next().unwrap().contains('@'))
        {
            return Err("experimental read_zarr accepts only anonymous HTTP URL roots".into());
        }
        if http {
            let authority = path.split_once("://").unwrap().1.split('/').next().unwrap();
            let ipv4 = authority == "127.0.0.1" || authority.strip_prefix("127.0.0.1:")
                .is_some_and(|p| p.parse::<u16>().is_ok());
            let ipv6 = authority == "[::1]" || authority.strip_prefix("[::1]:")
                .is_some_and(|p| p.parse::<u16>().is_ok());
            if !ipv4 && !ipv6 {
                return Err("experimental read_zarr HTTP is restricted to controlled loopback fixtures".into());
            }
        } else {
            check_local_fs(ctx, &path, err)?;
        }

        let array = alias(info, "array_path", "array", err)?;
        let group = alias(info, "group_path", "group", err)?;
        let selection = match (array, group) {
            (Some(_), Some(_)) => return Err("use either group_path= or array_path=, not both".into()),
            (Some(a), None) => Selection::Array(a.trim().trim_matches('/').into()),
            (None, Some(g)) => Selection::Node(tree::normalize_group(&g)),
            (None, None) => Selection::Store,
        };
        let dims = named(info, "dims", err)?.map(|v| -> Result<_> {
            v.children(err)?.into_iter().map(|i| i.ok_or("dims must contain non-null dimension names")?.string(err)).collect()
        }).transpose()?;
        let table = alias(info, "table_name", "table", err)?;
        let decode_times = named(info, "decode_times", err)?.map(|v| v.bool(err)).transpose()?.unwrap_or(true);
        let bounds = named(info, "bounds", err)?.map(|v| bounds(v, err)).transpose()?.unwrap_or_default();
        let store = open_store(&path, None).map_err(|e| e.to_string())?;
        let data = bind_reader(&path, store, dims, table, selection, decode_times, &bounds)
            .map_err(|e| e.to_string())?;
        let mut f = null_mut();
        check!(duckdb_v2_context_get_factory(ctx, &mut f, err));
        for (name, col) in data.output_names.iter().zip(&data.columns) {
            let t = ty(f, &output_type(&col.on_disk_dtype, &col.encoding), err)?;
            check!(duckdb_v2_table_function_bind_add_result_column(out, &text(name), t.0, err));
        }
        let ptr = Box::into_raw(Box::new(Bind {
            scan: data, local_path: (!http).then_some(path),
            #[cfg(feature = "advisory-observer")]
            pruning,
            #[cfg(feature = "advisory-observer")]
            diagnostic_ordinals: Default::default(),
            #[cfg(feature = "advisory-observer")]
            diagnostic_masks: Default::default(),
        })).cast();
        let mut opaque = duckdb_v2_opaque { ptr, destroy: Some(drop_bind), equals: None };
        if duckdb_v2_function_bind_set_bind_data(info, &mut opaque, err) != OK {
            drop_bind(ptr);
            return Err(String::new());
        }
        Ok(())
    });
}

#[cfg(feature = "advisory-observer")]
unsafe extern "C" fn observe_filter(fi: duckdb_v2_table_function_filter_pushdown_info_handle,
                                    _:duckdb_v2_context_handle, _:Slot) {
    // Isolated research only: synchronization does not establish scan-local ownership.
    // Always retain exact DuckDB residuals (do not accept any predicates).
    let _=std::panic::catch_unwind(||{
        let mut p=null_mut();
        let mut error=null_mut();
        let rc=duckdb_v2_table_function_filter_pushdown_get_bind_data(fi,&mut p,&mut error);
        if !error.is_null() { duckdb_v2_error_info_destroy(&mut error); }
        if rc==OK && !p.is_null() {
            let b = &*p.cast::<Bind>();
            if b.pruning == PruningMode::Off { return; }
            if let Some((terms, _, Some((ordinals, masks)))) = crate::advisory_observer::observe(fi, &b.scan) {
                if terms > 0 {
                    let mut state = b.diagnostic_ordinals.lock().unwrap();
                    if let Some(previous) = state.as_mut() {
                        previous.retain(|i| ordinals.binary_search(i).is_ok());
                    } else {
                        *state = Some(ordinals);
                    }
                    if b.pruning == PruningMode::Cell {
                        let mut saved = b.diagnostic_masks.lock().unwrap();
                        if let Some(previous) = saved.as_mut() {
                            for (left, right) in previous.iter_mut().zip(masks) {
                                if let Some(right) = right {
                                    if let Some(left) = left { for (l, r) in left.iter_mut().zip(right) { *l &= r; } }
                                    else { *left = Some(right); }
                                }
                            }
                        } else { *saved = Some(masks); }
                    }
                }
            }
        }
    });
}

unsafe extern "C" fn init(info: duckdb_v2_table_function_init_global_info_handle,
                          ctx: duckdb_v2_context_handle, err: Slot) {
    guard(err, || {
        check_external_access(ctx, err)?;
        let (mut bind, mut count) = (null_mut(), 0);
        check!(duckdb_v2_table_function_init_global_get_bind_data(info, &mut bind, err));
        check!(duckdb_v2_table_function_init_global_get_column_count(info, &mut count, err));
        let bind = &*bind.cast::<Bind>();
        if let Some(path) = &bind.local_path { check_local_fs(ctx, path, err)?; }
        let b = &bind.scan;
        check!(duckdb_v2_table_function_init_global_set_max_threads(info, b.n_units().max(1) as u64, err));
        let mut columns = Vec::with_capacity(count as usize);
        for i in 0..count {
            let mut col = 0;
            check!(duckdb_v2_table_function_init_global_get_column_index(info, i, &mut col, err));
            columns.push(col as usize);
        }
        let state = init_reader(b, columns);
        #[cfg(feature = "advisory-observer")]
        let state = {
            let mut state = state;
            state.diagnostic_ordinals = bind.diagnostic_ordinals.lock().unwrap().clone();
            state.diagnostic_masks = bind.diagnostic_masks.lock().unwrap().clone();
            state
        };
        let ptr = Box::into_raw(Box::new(state)).cast();
        let mut opaque = duckdb_v2_opaque { ptr, destroy: Some(drop_init), equals: None };
        if duckdb_v2_table_function_init_global_set_global_state(info, &mut opaque, err) != OK {
            drop_init(ptr);
            return Err(String::new());
        }
        Ok(())
    });
}

struct Output {
    vector: duckdb_v2_vector_handle,
    data: *mut c_void,
}
struct Sink<'a> {
    outputs: &'a mut [Output],
    factory: duckdb_v2_factory_handle,
    error_slot: Slot,
    failed: bool,
}
struct VecSink<'a> {
    output: &'a mut Output,
    factory: duckdb_v2_factory_handle,
    error_slot: Slot,
    failed: &'a mut bool,
}
impl ChunkSink for Sink<'_> {
    type Vector<'b> = VecSink<'b> where Self: 'b;
    fn vector(&mut self, column: usize) -> Self::Vector<'_> {
        VecSink { output: &mut self.outputs[column], factory: self.factory,
                  error_slot: self.error_slot, failed: &mut self.failed }
    }
}
impl VectorSink for VecSink<'_> {
    unsafe fn as_mut_ptr<T>(&mut self) -> *mut T { self.output.data.cast() }
    fn set_null(&mut self, row: usize) {
        if !*self.failed {
            *self.failed = unsafe { duckdb_v2_vector_set_null(self.output.vector, row as u64, self.error_slot) != OK };
        }
    }
    fn write_string(&mut self, row: usize, s: &str) {
        if *self.failed { return; }
        let mut v = Value(null_mut());
        unsafe {
            *self.failed = duckdb_v2_value_create_varchar(self.factory, &text(s), &mut v.0, self.error_slot) != OK
                || duckdb_v2_vector_set_value(self.output.vector, row as u64, v.0, self.error_slot) != OK;
        }
    }
}
unsafe extern "C" fn exec(info: duckdb_v2_table_function_exec_info_handle,
                          ctx: duckdb_v2_context_handle, err: Slot) {
    guard(err, || {
        let (mut bind, mut state, mut chunk, mut count, mut capacity, mut f) = (null_mut(), null_mut(), null_mut(), 0, 0, null_mut());
        check!(duckdb_v2_table_function_exec_get_bind_data(info, &mut bind, err));
        check!(duckdb_v2_table_function_exec_get_global_state(info, &mut state, err));
        check!(duckdb_v2_table_function_exec_get_output_chunk(info, &mut chunk, err));
        check!(duckdb_v2_data_chunk_get_vector_count(chunk, &mut count, err));
        check!(duckdb_v2_data_chunk_get_capacity(chunk, &mut capacity, err));
        check!(duckdb_v2_context_get_factory(ctx, &mut f, err));
        let mut outputs = Vec::with_capacity(count as usize);
        for i in 0..count {
            let (mut vec, mut data) = (null_mut(), null_mut());
            check!(duckdb_v2_data_chunk_get_vector(chunk, i, &mut vec, err));
            // The public C v2 API checks NULL and VARCHAR writes against declared size.
            check!(duckdb_v2_vector_set_size(vec, capacity, err));
            check!(duckdb_v2_vector_get_data_mutable(vec, &mut data, err));
            outputs.push(Output { vector: vec, data });
        }
        if outputs.is_empty() { return Err("experimental reader received no cardinality vector".into()); }
        let mut out = Sink { outputs: &mut outputs, factory: f, error_slot: err, failed: false };
        let rows = scan_reader(&(*bind.cast::<Bind>()).scan, &*state.cast::<ReadZarrInit>(), &mut out, capacity as usize)
            .map_err(|e| e.to_string())?;
        if out.failed { return Err(String::new()); }
        for output in outputs {
            check!(duckdb_v2_vector_set_size(output.vector, rows as u64, err));
        }
        Ok(())
    });
}

/// # Safety
/// Called only by the pinned DuckDB C v2 loader with a live input.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn zarrv2_init_c_api_v2(input: *mut duckdb_v2_extension_input) {
    let Some(i) = input.as_ref() else { return };
    // DuckDB verifies API negotiation on every load into a database, even
    // when the OS maps an already loaded library. libduckdb-sys publishes its
    // version-pinned function pointers atomically; serialize negotiations.
    static API_NEGOTIATION: Mutex<()> = Mutex::new(());
    {
        let _lock = API_NEGOTIATION.lock().unwrap_or_else(|e| e.into_inner());
        if duckdb_rs_extension_api_v2_init(i, "v2.0.0") != Ok(true) {
            return;
        }
    }
    guard(i.err, || {
        let (mut factory, mut function, mut sig) = (null_mut(), null_mut(), null_mut());
        check!(duckdb_v2_context_get_factory(i.context, &mut factory, i.err));
        check!(duckdb_v2_table_function_create(factory, &mut function, i.err));
        let registered = (|| {
            use DUCKDB_V2_FUNCTION_PARAMETER_KIND::*;
            check!(duckdb_v2_table_function_set_name(function, &text("read_zarr_experimental"), i.err));
            check!(duckdb_v2_table_function_get_signature(function, &mut sig, i.err));
            let varchar = ty(factory, "VARCHAR", i.err)?;
            check!(duckdb_v2_function_signature_add_parameter(sig, &text("path"), varchar.0,
                null_mut(), DUCKDB_V2_FUNCTION_PARAMETER_KIND_POSITIONAL_ONLY, i.err));
            for (name, type_name) in [
                ("dims", "VARCHAR[]"), ("bounds", "VARCHAR[][]"), ("decode_times", "BOOLEAN"),
                ("table_name", "VARCHAR"), ("table", "VARCHAR"), ("array_path", "VARCHAR"),
                ("array", "VARCHAR"), ("group_path", "VARCHAR"), ("group", "VARCHAR"),
            ] {
                let t = ty(factory, type_name, i.err)?;
                let mut val = Value(null_mut());
                check!(duckdb_v2_value_create_null(factory, t.0, &mut val.0, i.err));
                check!(duckdb_v2_function_signature_add_parameter(sig, &text(name), t.0,
                    val.0, DUCKDB_V2_FUNCTION_PARAMETER_KIND_NAMED_ONLY, i.err));
            }
            let mut pruning_default = Value(null_mut());
            check!(duckdb_v2_value_create_varchar(factory, &text("off"), &mut pruning_default.0, i.err));
            check!(duckdb_v2_function_signature_add_parameter(sig, &text("pruning"), varchar.0,
                pruning_default.0, DUCKDB_V2_FUNCTION_PARAMETER_KIND_NAMED_ONLY, i.err));
            check!(duckdb_v2_table_function_set_projection_pushdown(function, true, i.err));
            #[cfg(feature = "advisory-observer")]
            check!(duckdb_v2_table_function_set_filter_pushdown_callback(function, Some(observe_filter), i.err));
            check!(duckdb_v2_table_function_set_bind_callback(function, Some(bind), i.err));
            check!(duckdb_v2_table_function_set_init_global_callback(function, Some(init), i.err));
            check!(duckdb_v2_table_function_set_exec_callback(function, Some(exec), i.err));
            check!(duckdb_v2_extension_register_table_function(i.extension, function, i.err));
            Ok(())
        })();
        duckdb_v2_table_function_destroy(&mut function);
        registered
    });
}
