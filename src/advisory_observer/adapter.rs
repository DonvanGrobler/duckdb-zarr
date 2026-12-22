// Adapt only direct, exactly typed coordinate terms. All predicates remain SQL residuals.
use libduckdb_sys::v2::*;
use super::planner::{Conjunct, Kind, Op, Value};
use std::ptr::null_mut;
use DUCKDB_V2_EXPRESSION_TYPE as E;
use DUCKDB_V2_LOGICAL_TYPE_ID as T;

fn try_api(f: impl FnOnce(*mut duckdb_v2_error_info_handle) -> DUCKDB_V2_ERROR) -> Option<()> {
    let mut error = null_mut();
    let rc = f(&mut error);
    if !error.is_null() {
        unsafe { duckdb_v2_error_info_destroy(&mut error); }
    }
    (rc == DUCKDB_V2_ERROR::DUCKDB_V2_ERROR_NONE).then_some(())
}

unsafe fn kind(expr: duckdb_v2_expression_handle) -> Option<Kind> {
    let mut ty = null_mut();
    try_api(|e| duckdb_v2_expression_get_return_type(expr, &mut ty, e))?;
    let mut id = T::DUCKDB_V2_LOGICAL_TYPE_ID_INVALID;
    let rc = try_api(|e| duckdb_v2_logical_type_get_id(ty, &mut id, e));
    duckdb_v2_logical_type_destroy(&mut ty);
    rc?;
    Some(match id {
        T::DUCKDB_V2_LOGICAL_TYPE_ID_TINYINT => Kind::I8,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_SMALLINT => Kind::I16,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_INTEGER => Kind::I32,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_BIGINT => Kind::I64,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_UTINYINT => Kind::U8,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_USMALLINT => Kind::U16,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_UINTEGER => Kind::U32,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_UBIGINT => Kind::U64,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_FLOAT => Kind::F32,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_DOUBLE => Kind::F64,
        T::DUCKDB_V2_LOGICAL_TYPE_ID_TIMESTAMP => Kind::TimestampMicros,
        _ => return None,
    })
}

unsafe fn constant(expr: duckdb_v2_expression_handle, k: Kind) -> Option<Value> {
    let mut raw = null_mut();
    try_api(|e| duckdb_v2_expression_constant_get_value(expr, &mut raw, e))?;
    let typed = (|| {
        let mut null = false;
        try_api(|e| duckdb_v2_value_is_null(raw, &mut null, e))?;
        if null { return None; }
        macro_rules! read {
            ($get:ident, $kind:ident) => {{
                let mut v = Default::default();
                try_api(|e| $get(raw, &mut v, e))?;
                Value::$kind(v)
            }};
        }
        let value = match k {
            Kind::I8 => read!(duckdb_v2_value_get_tinyint, I8),
            Kind::I16 => read!(duckdb_v2_value_get_smallint, I16),
            Kind::I32 => read!(duckdb_v2_value_get_int, I32),
            Kind::I64 => read!(duckdb_v2_value_get_bigint, I64),
            Kind::U8 => read!(duckdb_v2_value_get_utinyint, U8),
            Kind::U16 => read!(duckdb_v2_value_get_usmallint, U16),
            Kind::U32 => read!(duckdb_v2_value_get_uint, U32),
            Kind::U64 => read!(duckdb_v2_value_get_ubigint, U64),
            Kind::F32 => read!(duckdb_v2_value_get_float, F32),
            Kind::F64 => read!(duckdb_v2_value_get_double, F64),
            Kind::TimestampMicros => read!(duckdb_v2_value_get_timestamp, TimestampMicros),
        };
        match value {
            Value::F32(x) if !x.is_finite() => None,
            Value::F64(x) if !x.is_finite() => None,
            Value::TimestampMicros(i64::MIN | i64::MAX) => None,
            _ => Some(value),
        }
    })();
    duckdb_v2_value_destroy(&mut raw);
    typed
}
unsafe fn expr_type(expr: duckdb_v2_expression_handle) -> Option<E> {
    let mut ty = E::DUCKDB_V2_EXPRESSION_TYPE_INVALID;
    try_api(|e| duckdb_v2_expression_get_type(expr, &mut ty, e))?;
    Some(ty)
}
unsafe fn child(ex: duckdb_v2_expression_handle, i: u64) -> Option<duckdb_v2_expression_handle> {
    let mut out = null_mut();
    try_api(|e| duckdb_v2_expression_get_child(ex, i, &mut out, e))?;
    Some(out)
}
unsafe fn term(fi: duckdb_v2_table_function_filter_pushdown_info_handle,
               ex: duckdb_v2_expression_handle, ty: E, columns: &[Option<(usize,Kind)>]) -> Option<Conjunct> {
    use E::*;
    let mut op = match ty {
        DUCKDB_V2_EXPRESSION_TYPE_COMPARE_EQUAL => Op::Eq,
        DUCKDB_V2_EXPRESSION_TYPE_COMPARE_LESSTHAN => Op::Lt,
        DUCKDB_V2_EXPRESSION_TYPE_COMPARE_LESSTHANOREQUALTO => Op::Le,
        DUCKDB_V2_EXPRESSION_TYPE_COMPARE_GREATERTHAN => Op::Gt,
        DUCKDB_V2_EXPRESSION_TYPE_COMPARE_GREATERTHANOREQUALTO => Op::Ge,
        _ => return None,
    };
    let (a,b) = (child(ex,0)?,child(ex,1)?);
    let col = DUCKDB_V2_EXPRESSION_TYPE_BOUND_COLUMN_REF;
    let lit = DUCKDB_V2_EXPRESSION_TYPE_VALUE_CONSTANT;
    let (c,v) = match (expr_type(a)?,expr_type(b)?) {
        (x,y) if x==col && y==lit => (a,b),
        (x,y) if y==col && x==lit => {
            op = match op {Op::Eq=>Op::Eq,Op::Lt=>Op::Gt,Op::Le=>Op::Ge,Op::Gt=>Op::Lt,Op::Ge=>Op::Le};
            (b,a)
        },
        _ => return None,
    };
    compare(fi,c,v,op,columns)
}
unsafe fn compare(fi: duckdb_v2_table_function_filter_pushdown_info_handle,
                  c:duckdb_v2_expression_handle, v:duckdb_v2_expression_handle,
                  op:Op, columns:&[Option<(usize,Kind)>]) -> Option<Conjunct> {
    let (mut slot,mut declared)=(0,0);
    if expr_type(c)?!=E::DUCKDB_V2_EXPRESSION_TYPE_BOUND_COLUMN_REF ||
       expr_type(v)?!=E::DUCKDB_V2_EXPRESSION_TYPE_VALUE_CONSTANT {return None;}
    try_api(|e| duckdb_v2_expression_column_ref_get_index(c,&mut slot,e))?;
    try_api(|e| duckdb_v2_table_function_filter_pushdown_get_column_index(fi,slot,&mut declared,e))?;
    let (axis,k)=columns.get(usize::try_from(declared).ok()?).copied().flatten()?;
    if kind(c)? != k || kind(v)? != k { return None; }
    Some(Conjunct::Direct {axis,op,constant:constant(v,k)?})
}

unsafe fn between(fi:duckdb_v2_table_function_filter_pushdown_info_handle,
                  ex:duckdb_v2_expression_handle, columns:&[Option<(usize,Kind)>]) -> Option<[Conjunct;2]> {
    let c=child(ex,0)?;
    // Public API exposes children but not strictness flags. Inclusive endpoints give a
    // conservative enclosure for strict, mixed and inclusive forms. Preserve exact SQL.
    Some([compare(fi,c,child(ex,1)?,Op::Ge,columns)?,
          compare(fi,c,child(ex,2)?,Op::Le,columns)?])
}

unsafe fn walk(fi: duckdb_v2_table_function_filter_pushdown_info_handle,
               ex: duckdb_v2_expression_handle, columns: &[Option<(usize,Kind)>],
               fuel: &mut usize, depth: usize, out: &mut Vec<Conjunct>) {
    if depth > 16 || *fuel == 0 { return; }
    *fuel-=1;
    let Some(ty) = expr_type(ex) else {return};
    if ty==E::DUCKDB_V2_EXPRESSION_TYPE_CONJUNCTION_AND {
        let mut n=0;
        if try_api(|e| duckdb_v2_expression_get_child_count(ex,&mut n,e)).is_some() {
            for i in 0..n.min(*fuel as u64) {
                if let Some(c)=child(ex,i) {walk(fi,c,columns,fuel,depth+1,out);}
            }
        }
    } else if ty==E::DUCKDB_V2_EXPRESSION_TYPE_COMPARE_BETWEEN {
        if let Some(t)=between(fi,ex,columns) {out.extend(t);}
    } else if let Some(t)=term(fi,ex,ty,columns) {
        out.push(t);
    }
}

/// # Safety
/// Caller must pass the live borrowed filter callback info from this invocation.
/// Returns only owned values. Never registers/accepts a filter or mutates bind data.
pub(crate) unsafe fn read_terms(fi: duckdb_v2_table_function_filter_pushdown_info_handle,
                                columns: &[Option<(usize,Kind)>]) -> Vec<Conjunct> {
    let mut n=0;
    let mut fuel=256;
    let mut out=Vec::new();
    if try_api(|e| duckdb_v2_table_function_filter_pushdown_get_filter_count(fi,&mut n,e)).is_some() {
        for i in 0..n.min(fuel as u64) {
            let mut expr=null_mut();
            if try_api(|e| duckdb_v2_table_function_filter_pushdown_get_filter(fi,i,&mut expr,e)).is_some() {
                walk(fi,expr,columns,&mut fuel,0,&mut out);
            }
        }
    }
    out
}
