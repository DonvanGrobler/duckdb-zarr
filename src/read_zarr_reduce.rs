//! Private v1 explicit chunk reduction. Never changes ordinary SQL plans.
use super::*;
use crate::exact_f32::ExactF32;
use crate::zarr_reader::types::ColumnValues;
use std::cmp::Ordering as Cmp;
use zarr_core::decode::{matches_float_sentinel, read_as_f64_pub};

pub struct ReduceVTab;
pub struct ReduceBind {
    scan: ReadZarrBind,
    group: Option<usize>,
    keys: Vec<Option<i64>>,
    value_name: String,
    projected: HashMap<usize, usize>,
    diag: bool,
}
pub struct ReduceInit {
    reader: ReadZarrInit,
    next: AtomicUsize,
}
#[derive(Clone, Copy, Default)]
struct Partial {
    selected: i64,
    valid: i64,
    sum: f64,
    exact: ExactF32,
    min: f64,
    max: f64,
}
fn duck_cmp(a: f64, b: f64) -> Cmp {
    match (a.is_nan(), b.is_nan()) {
        (true, true) => Cmp::Equal,
        (true, false) => Cmp::Greater,
        (false, true) => Cmp::Less,
        _ => a.partial_cmp(&b).unwrap(),
    }
}
impl Partial {
    fn push<const EXACT: bool>(&mut self, value: Option<f64>) {
        self.selected += 1;
        if let Some(v) = value {
            if self.valid == 0 {
                self.min = v;
                self.max = v;
            } else {
                if duck_cmp(v, self.min).is_lt() { self.min = v; }
                if duck_cmp(v, self.max).is_gt() { self.max = v; }
            }
            if EXACT { self.exact.push(v as f32); } else { self.sum += v; }
            self.valid += 1;
        }
    }
}

impl VTab for ReduceVTab {
    type BindData = ReduceBind;
    type InitData = ReduceInit;

    fn bind(info: &BindInfo) -> Result<ReduceBind, Box<dyn std::error::Error>> {
        let scan = bind_read_plan(info)?;
        let ScanPlan::Cells(cells) = &scan.plan else {
            return Err("read_zarr_reduce requires one dense variable".into());
        };
        let mut data = scan.columns.iter().enumerate().filter(|(_, c)| !c.is_coord);
        let (col_idx, value) = data.next().ok_or("no data variable")?;
        if data.next().is_some() || !scan.sparse.is_empty() || !cells.subset_reads.is_empty() {
            return Err("read_zarr_reduce requires one dense, chunk-aligned variable".into());
        }
        if scan.arrays.values().chain(scan.masks.values())
            .any(|a| a.chunk_grid().metadata().name() != "regular")
        {
            return Err("read_zarr_reduce requires regular chunk grids".into());
        }
        scan.table_chunk_shape.iter().try_fold(1usize, |n, &d| {
            n.checked_mul(usize::try_from(d).ok()?)
        }).ok_or("chunk shape exceeds native address space")?;
        let max_int = match value.on_disk_dtype {
            ZarrDtype::Int8 => 128u128,
            ZarrDtype::UInt8 => 255,
            ZarrDtype::Int16 => 32768,
            ZarrDtype::UInt16 => 65535,
            ZarrDtype::Int32 => 2147483648,
            ZarrDtype::UInt32 => 4294967295,
            ZarrDtype::Float32 => 0,
            _ => return Err("read_zarr_reduce supports Float32 and <=32-bit integer values only".into()),
        };
        if !matches!(value.encoding, ColumnEncoding::Plain) {
            return Err("read_zarr_reduce does not support encoded values".into());
        }
        let n = scan.table_shape.iter().try_fold(1u128, |n, d| n.checked_mul(*d as u128))
            .ok_or("shape overflow")?;
        if n > i64::MAX as u128 || max_int.checked_mul(n).is_none_or(|a| a > (1u128 << 53)) {
            return Err("count or integer sum exceeds exact reducer envelope".into());
        }
        let (group, keys) = if let Some(p) = info.get_named_parameter("group_axis") {
            let name = p.to_string();
            let axis = scan.columns.iter()
                .find(|c| c.is_coord && c.name == name)
                .and_then(|c| c.dim_idx)
                .ok_or("unknown group_axis")?;
            if scan.table_chunk_shape[axis] > unsafe { duckdb::ffi::duckdb_vector_size() as u64 } {
                return Err("group_axis chunk exceeds vector capacity".into());
            }
            let n = scan.table_shape[axis] as usize;
            let keys = if let Some(c) = scan.coord_arrays.get(&name) {
                if !c.dtype.is_integer() || !matches!(c.encoding, ColumnEncoding::Plain) {
                    return Err("group_axis must be a plain integer coordinate or ordinal".into());
                }
                (0..n).map(|i| match c.data.key_at(i) {
                    Some(v) if v.abs() < (1u64 << 53) as f64 => Ok(Some(v as i64)),
                    Some(_) => Err("group_axis coordinate exceeds exact integer precision"),
                    None => Ok(None),
                }).collect::<Result<Vec<_>, _>>()?
            } else {
                (0..n).map(|i| Some(i as i64)).collect()
            };
            (Some(axis), keys)
        } else {
            (None, vec![])
        };
        for name in ["group_key", "selected_count", "valid_count"] {
            info.add_result_column(name, LogicalTypeId::Bigint.into());
        }
        for name in ["partial_sum", "partial_min", "partial_max"] {
            info.add_result_column(name, LogicalTypeId::Double.into());
        }
        info.add_result_column("partial_exact", LogicalTypeId::Blob.into());
        Ok(ReduceBind { diag: std::env::var_os("B5A_DIAG").is_some(), value_name: value.name.clone(), scan, group, keys, projected: HashMap::from([(col_idx, 0)]) })
    }

    fn init(info: &InitInfo) -> Result<ReduceInit, Box<dyn std::error::Error>> {
        let b = unsafe { &*info.get_bind_data::<ReduceBind>() };
        info.set_max_threads(b.scan.n_units().max(1) as u64);
        Ok(ReduceInit { next: AtomicUsize::new(0), reader: init_reader(&b.scan, b.projected.keys().copied()) })
    }

    fn func(info: &TableFunctionInfo<Self>, out: &mut DataChunkHandle) -> Result<(), Box<dyn std::error::Error>> {
        let b = info.get_bind_data();
        let init = info.get_init_data();
        let ScanPlan::Cells(cells) = &b.scan.plan else { unreachable!() };
        loop {
            let ix = init.next.fetch_add(1, Ordering::Relaxed);
            let Some(unit) = cells.work_units.get(ix) else { out.set_len(0); return Ok(()); };
            let decoded = decode_work_unit(&b.scan, &init.reader, cells, unit, &b.projected)?;
            let values = &decoded[&b.value_name];
            let mask = values.values.as_masked();
            let fixed = if let Some(m) = mask { m.values.as_fixed() } else { values.values.as_fixed() }
                .ok_or("reducer expected fixed-width chunk")?;
            let origin: Vec<usize> = unit.chunk_indices.iter().zip(&b.scan.table_chunk_shape)
                .map(|(i,k)| (i*k) as usize).collect();
            let extent: Vec<usize> = b.scan.table_shape.iter().zip(&origin).zip(&b.scan.table_chunk_shape)
                .map(|((&s,&o),&k)| (s as usize-o).min(k as usize)).collect();
            let mut stride = vec![1; origin.len()];
            for a in (0..origin.len().saturating_sub(1)).rev() {
                stride[a] = stride[a+1] * b.scan.table_chunk_shape[a+1] as usize;
            }
            let mut parts = vec![Partial::default(); b.group.map_or(1, |a| extent[a])];
            let reduce_start = b.diag.then(std::time::Instant::now);
            let is_float = fixed.dtype == ZarrDtype::Float32;
            let load = |i| {
                if mask.is_some_and(|m| m.mask[i] != 0) { return None; }
                if is_float {
                    let v = read_as_f64_pub(&fixed.bytes, &fixed.dtype, i*4);
                    if matches_float_sentinel(v, &fixed.sentinel) { None } else { Some(v) }
                } else { fixed.key_at(i) }
            };
            if is_float {
                visit::<true,_>(0,0,0,&origin,&extent,&stride,&b.scan.index_masks,b.group,&mut parts,&load);
            } else {
                visit::<false,_>(0,0,0,&origin,&extent,&stride,&b.scan.index_masks,b.group,&mut parts,&load);
            }
            if let Some(start) = reduce_start {
                eprintln!("b5a_unit={} decoded={} selected={} partials={} reduction_ns={}",
                    ix, fixed.bytes.len()/fixed.elem_size(),
                    parts.iter().map(|p| p.selected).sum::<i64>(),
                    parts.iter().filter(|p| p.selected != 0).count(), start.elapsed().as_nanos());
            }
            let mut row = 0;
            for (g, p) in parts.iter().enumerate().filter(|(_, p)| p.selected != 0) {
                let key = b.group.and_then(|a| b.keys[origin[a]+g]);
                if let Some(v) = key { unsafe { *out.flat_vector(0).as_mut_ptr::<i64>().add(row)=v; } }
                else { out.flat_vector(0).set_null(row); }
                unsafe {
                    *out.flat_vector(1).as_mut_ptr::<i64>().add(row)=p.selected;
                    *out.flat_vector(2).as_mut_ptr::<i64>().add(row)=p.valid;
                }
                for (j,v) in [p.sum,p.min,p.max].into_iter().enumerate() {
                    let mut vec = out.flat_vector(j+3);
                    if p.valid == 0 || (j == 0 && is_float) { vec.set_null(row); }
                    else { unsafe { *vec.as_mut_ptr::<f64>().add(row)=v; } }
                }
                if is_float && p.valid > 0 {
                    let mut buf = [0u8;56];
                    for (dst, v) in buf.chunks_exact_mut(8).zip(p.exact.a.into_iter().chain([p.exact.flags])) {
                        dst.copy_from_slice(&v.to_le_bytes());
                    }
                    unsafe {
                        let vec = duckdb::ffi::duckdb_data_chunk_get_vector(out.get_ptr(),6);
                        duckdb::ffi::duckdb_vector_assign_string_element_len(vec,row as u64,buf.as_ptr().cast(),56);
                    }
                } else { out.flat_vector(6).set_null(row); }
                row+=1;
            }
            if row!=0 { out.set_len(row); return Ok(()); }
        }
    }
    fn parameters() -> Option<Vec<LogicalTypeHandle>> { ReadZarrVTab::parameters() }
    fn named_parameters() -> Option<Vec<(String,LogicalTypeHandle)>> {
        let mut p = ReadZarrVTab::named_parameters().unwrap();
        p.push(("group_axis".to_string(), LogicalTypeId::Varchar.into()));
        Some(p)
    }
}

// Traverse actual clipped extents using native padded strides; no per-cell division
// or index-vector allocation. If no bounds on the last dimension, the compiler
// sees a contiguous walk of one row within the decoded chunk.
#[allow(clippy::too_many_arguments)]
fn visit<const EXACT: bool, F: Fn(usize)->Option<f64>>(
    axis:usize, base:usize, group:usize,
    origin:&[usize], extent:&[usize], stride:&[usize],
    masks:&[Option<Vec<bool>>], group_axis:Option<usize>, partial:&mut [Partial],
    value:&F,
) {
    if axis==extent.len() { partial[group].push::<EXACT>(value(base)); return; }
    for i in 0..extent[axis] {
        if masks[axis].as_ref().is_some_and(|m| !m[origin[axis]+i]) { continue; }
        let g = if group_axis==Some(axis) { i } else { group };
        if axis+1==extent.len() { partial[g].push::<EXACT>(value(base+i)); }
        else { visit::<EXACT,_>(axis+1,base+i*stride[axis],g,origin,extent,stride,masks,group_axis,partial,value); }
    }
}
