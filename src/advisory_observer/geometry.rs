use super::planner::{Axis, Candidates, Conjunct};

/// Select ordinals into an existing dense work list. None => leave baseline untouched.
/// Row masks and projection must NOT be changed by this advisory selector.
/// Caller must separately guarantee hint ownership; never use for sparse/ragged scans.
pub(crate) fn dense_ordinals<'a>(
    shape: &[u64],
    chunks: &[u64],
    axes: &[Axis<'_>],
    terms: &[Conjunct],
    units: impl ExactSizeIterator<Item = &'a [u64]>,
    max_bytes: usize,
) -> Option<(Vec<usize>, Vec<Option<Vec<bool>>>)> {
    if !terms.iter().any(|t| matches!(t, Conjunct::Direct {..}))
        || shape.len() != chunks.len()
        || shape.len() != axes.len()
        || axes.iter().zip(shape).any(|(a,n)| u64::try_from(a.len).ok()!=Some(*n))
        || chunks.contains(&0)
    { return None; }
    let overhead = units.len().checked_mul(std::mem::size_of::<usize>())?
        .checked_add(shape.len().checked_mul(std::mem::size_of::<std::ops::Range<usize>>())?)?;
    let candidates = Candidates::from_conjuncts(axes,terms,max_bytes.checked_sub(overhead)?)?;
    let mut ranges=Vec::new();
    ranges.try_reserve_exact(shape.len()).ok()?;
    let mut kept=Vec::new();
    kept.try_reserve_exact(units.len()).ok()?;
    let n=units.len();
    for (i,u) in units.enumerate() {
        if u.len()!=shape.len() {return None;}
        ranges.clear();
        for ((&idx,&chunk),&len) in u.iter().zip(chunks).zip(shape) {
            let from=idx.checked_mul(chunk)?;
            if from>=len {return None;}
            ranges.push(usize::try_from(from).ok()? .. usize::try_from(from.saturating_add(chunk).min(len)).ok()?);
        }
        if candidates.may_contain_rows(&ranges) { kept.push(i); }
    }
    let _ = n;
    Some((kept, candidates.into_masks()))
}
