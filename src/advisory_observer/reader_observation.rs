use crate::read_zarr::{ReadZarrBind, ScanPlan};
use crate::zarr_reader::{
    scan::fill_element,
    sink::VectorSink,
    types::{ColumnEncoding, ColumnValues, CoordArray, ZarrDtype},
};
use libduckdb_sys::v2::*;
use super::{adapter,geometry,planner::{Axis, Conjunct, Coordinate, Kind, Value}};

fn kind(coord:&CoordArray)->Option<Kind>{
    use ZarrDtype::*;
    match coord.encoding {
        ColumnEncoding::CfTime(_) if coord.dtype.is_integer() || matches!(coord.dtype,Float32|Float64)
            => return Some(Kind::TimestampMicros),
        ColumnEncoding::Plain => {},
        _ => return None,
    }
    Some(match coord.dtype {
        Int8=>Kind::I8,Int16=>Kind::I16,Int32=>Kind::I32,Int64=>Kind::I64,
        UInt8=>Kind::U8,UInt16=>Kind::U16,UInt32=>Kind::U32,UInt64=>Kind::U64,
        Float32=>Kind::F32,Float64=>Kind::F64,
        Bool|String=>return None,
    })
}

// Reuse the reader's typed scalar emitter for exact fill and CF-time rules. These observed
// kinds cannot emit values wider or more strictly aligned than this one slot.
#[repr(C, align(8))]
struct Slot { bytes:[u8;8], is_null:bool }
impl VectorSink for Slot {
    unsafe fn as_mut_ptr<T>(&mut self)->*mut T {
        assert!(std::mem::size_of::<T>()<=8 && std::mem::align_of::<T>()<=8);
        self.bytes.as_mut_ptr().cast()
    }
    fn set_null(&mut self,row:usize){assert_eq!(row,0);self.is_null=true;}
    fn write_string(&mut self,_row:usize,_value:&str){unreachable!("no string observation")}
}
fn read_coord(data:&dyn ColumnValues, coord:&CoordArray, k:Kind, row:usize)->Coordinate{
    let mut d=data;
    let mut budget=8;
    while let Some(m)=d.as_masked() {
        if budget==0 {return Coordinate::Unknown;}
        budget-=1;
        match m.mask.get(row) {
            Some(0)=>d=m.values.as_ref(),
            Some(_)=>return Coordinate::SqlNull,
            None=>return Coordinate::Unknown,
        }
    }
    let Some(f)=d.as_fixed() else {return Coordinate::Unknown};
    if f.dtype!=coord.dtype || !matches!((&f.encoding,k),
          (ColumnEncoding::CfTime(_),Kind::TimestampMicros) | (ColumnEncoding::Plain,Kind::I8|Kind::I16|Kind::I32|Kind::I64|Kind::U8|Kind::U16|Kind::U32|Kind::U64|Kind::F32|Kind::F64))
        || row.checked_add(1).and_then(|r|r.checked_mul(f.elem_size())).is_none_or(|end|end>f.bytes.len())
    {return Coordinate::Unknown;}
    let mut slot=Slot{bytes:[0;8],is_null:false};
    fill_element(&mut slot,&f.bytes,&f.dtype,&f.encoding,&f.sentinel,row,f.elem_size(),0);
    if slot.is_null {return Coordinate::SqlNull;}
    macro_rules! read {($t:ty,$v:ident)=>{Value::$v(<$t>::from_ne_bytes(slot.bytes[..std::mem::size_of::<$t>()].try_into().unwrap()))};}
    Coordinate::Known(match k {
        Kind::I8=>read!(i8,I8),Kind::I16=>read!(i16,I16),Kind::I32=>read!(i32,I32),Kind::I64=>read!(i64,I64),
        Kind::U8=>read!(u8,U8),Kind::U16=>read!(u16,U16),Kind::U32=>read!(u32,U32),Kind::U64=>read!(u64,U64),
        Kind::F32=>read!(f32,F32),Kind::F64=>read!(f64,F64),Kind::TimestampMicros=>read!(i64,TimestampMicros),
    })
}

/// Synchronous observer. Borrowed C expression handles and advisory masks do not escape.
/// The actual scan always uses the unchanged WorkUnit list plus DuckDB's SQL residual.
pub(crate) unsafe fn observe(
    fi:duckdb_v2_table_function_filter_pushdown_info_handle,
    b:&ReadZarrBind,
)->Option<(usize,usize,Option<(Vec<usize>, Vec<Option<Vec<bool>>>)>)> {
    if !b.sparse.is_empty() {return None;}
    let ScanPlan::Cells(cells)=&b.plan else {return None;};
    let mut coord_by_axis=vec![None;b.table_shape.len()];
    let schema:Vec<_>=b.columns.iter().map(|column|{
        let axis=column.dim_idx?;
        let c=b.coord_arrays.get(&column.name)?;
        let k=kind(c)?;
        *coord_by_axis.get_mut(axis)?=Some((k,c));
        Some((axis,k))
    }).collect();
    let terms=adapter::read_terms(fi,&schema);
    const MAX:usize=16<<20;
    let mut bytes=MAX;
    let mut values:Vec<Option<Vec<Coordinate>>>=(0..coord_by_axis.len()).map(|_|None).collect();
    for (axis,x) in coord_by_axis.iter().enumerate() {
        if !terms.iter().copied().any(|t| matches!(t,Conjunct::Direct{axis:a,..} if a==axis)){continue;}
        let (k,c)=x.as_ref()?;
        let n=usize::try_from(b.table_shape[axis]).ok()?;
        bytes=bytes.checked_sub(n.checked_mul(std::mem::size_of::<Coordinate>())?)?;
        let mut v=Vec::new();
        v.try_reserve_exact(n).ok()?;
        v.extend((0..n).map(|row|read_coord(c.data.as_ref(),c,*k,row)));
        values[axis]=Some(v);
    }
    let axes:Vec<_>=b.table_shape.iter().enumerate().map(|(i,&n)|{
        Some(Axis{len:n.try_into().ok()?,kind:coord_by_axis[i].map(|(k,_)|k),
             coords:values[i].as_deref(),explicit:b.index_masks.get(i)?.as_deref()})
    }).collect::<Option<_>>()?;
    let got=geometry::dense_ordinals(&b.table_shape,&b.table_chunk_shape,&axes,&terms,
        cells.work_units.iter().map(|wu|wu.chunk_indices.as_slice()),bytes);
    Some((terms.len(),cells.work_units.len(),got))
}
