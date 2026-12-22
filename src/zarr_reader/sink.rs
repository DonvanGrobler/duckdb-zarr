//! Typed output seam: the shared reader determines physical types and emits
//! decoded cells. The adapter owns the engine vector and its validity rules.
use duckdb::core::{DataChunkHandle, FlatVector, Inserter};

pub(crate) trait VectorSink {
    /// Caller must use the exact physical element type of this vector and
    /// write only within the chunk capacity for the current callback.
    unsafe fn as_mut_ptr<T>(&mut self) -> *mut T;
    fn set_null(&mut self, row: usize);
    fn write_string(&mut self, row: usize, value: &str);
}

pub(crate) trait ChunkSink {
    type Vector<'a>: VectorSink where Self: 'a;
    fn vector(&mut self, column: usize) -> Self::Vector<'_>;
}

impl VectorSink for FlatVector<'_> {
    unsafe fn as_mut_ptr<T>(&mut self) -> *mut T { FlatVector::as_mut_ptr(self) }
    fn set_null(&mut self, row: usize) { FlatVector::set_null(self, row) }
    fn write_string(&mut self, row: usize, value: &str) { self.insert(row, value); }
}

impl ChunkSink for DataChunkHandle {
    type Vector<'a> = FlatVector<'a>;
    fn vector(&mut self, column: usize) -> Self::Vector<'_> { self.flat_vector(column) }
}
