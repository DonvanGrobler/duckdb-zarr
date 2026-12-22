// Standalone prototype: only typed, static, direct-coordinate conjuncts.
// The adapter must supply reader-emitted coordinate values (including NULLs),
// not raw storage values, and must leave the entire SQL predicate as a residual.
use std::ops::Range;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Op { Eq, Lt, Le, Gt, Ge }

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Value {
    I8(i8), I16(i16), I32(i32), I64(i64),
    U8(u8), U16(u16), U32(u32), U64(u64),
    F32(f32), F64(f64),
    // Only the actual DuckDB TIMESTAMP (not TIMESTAMPTZ or other units).
    TimestampMicros(i64),
}
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Coordinate { SqlNull, Unknown, Known(Value) }

// Unsupported expressions are opaque: never extract a child from an OR, NOT,
// cast, or non-coordinate expression. Only independent AND terms are offered.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Conjunct {
    Direct { axis: usize, op: Op, constant: Value },
    Unsupported,
}

fn cmp<T: PartialOrd>(v: T, op: Op, c: T) -> bool {
    match op {Op::Eq=>v==c,Op::Lt=>v<c,Op::Le=>v<=c,Op::Gt=>v>c,Op::Ge=>v>=c}
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Kind { I8,I16,I32,I64,U8,U16,U32,U64,F32,F64,TimestampMicros }

impl Value {
    fn kind(self) -> Kind {
        match self {
            Self::I8(_)=>Kind::I8, Self::I16(_)=>Kind::I16, Self::I32(_)=>Kind::I32, Self::I64(_)=>Kind::I64,
            Self::U8(_)=>Kind::U8, Self::U16(_)=>Kind::U16, Self::U32(_)=>Kind::U32, Self::U64(_)=>Kind::U64,
            Self::F32(_)=>Kind::F32, Self::F64(_)=>Kind::F64,
            Self::TimestampMicros(_)=>Kind::TimestampMicros,
        }
    }

    fn supported(self) -> bool {
        match self {
            Self::F32(v) => v.is_finite(),
            Self::F64(v) => v.is_finite(),
            Self::TimestampMicros(v) => v != i64::MIN && v != i64::MAX,
            _ => true,
        }
    }
    fn may_pass(self, op: Op, c: Self) -> bool {
        use Value::*;
        if !self.supported() || !c.supported() { return true; }
        match (self,c) {
            (I8(a),I8(b))=>cmp(a,op,b), (I16(a),I16(b))=>cmp(a,op,b),
            (I32(a),I32(b))=>cmp(a,op,b), (I64(a),I64(b))=>cmp(a,op,b),
            (U8(a),U8(b))=>cmp(a,op,b), (U16(a),U16(b))=>cmp(a,op,b),
            (U32(a),U32(b))=>cmp(a,op,b), (U64(a),U64(b))=>cmp(a,op,b),
            (F32(a),F32(b))=>cmp(a,op,b), (F64(a),F64(b))=>cmp(a,op,b),
            (TimestampMicros(a),TimestampMicros(b))=>cmp(a,op,b),
            _=>true,
        }
    }
}

pub struct Axis<'a> {
    pub len: usize,
    pub kind: Option<Kind>,
    /// None means coordinate mapping unvalidated or unsupported.
    pub coords: Option<&'a [Coordinate]>,
    /// Exact pre-existing eligibility (e.g. explicit bounds), if present.
    pub explicit: Option<&'a [bool]>,
}

// Prefix counts enable constant-time tests of arbitrary non-aligned windows.
// Invalid metadata or exceeded budget abandons the new hint wholesale.
#[derive(Debug)]
pub struct Candidates { axes: Vec<(usize,Option<Vec<usize>>)> }
impl Candidates {
    pub fn from_conjuncts(axes: &[Axis<'_>], terms: &[Conjunct], max_prefix_bytes: usize)
        -> Option<Self>
    {
        let mut budget = max_prefix_bytes;
        let mut out = Vec::new();
        out.try_reserve_exact(axes.len()).ok()?;
        for (index, axis) in axes.iter().enumerate() {
            if axis.coords.is_some_and(|a| a.len()!=axis.len) ||
               axis.explicit.is_some_and(|a| a.len()!=axis.len) { return None; }
            let active = |t:&Conjunct| matches!(*t,
                Conjunct::Direct {axis:term_axis, constant, ..}
                    if term_axis==index && axis.kind==Some(constant.kind()) && constant.supported());
            if (axis.coords.is_none() || !terms.iter().any(active)) && axis.explicit.is_none() {
                out.push((axis.len,None));
                continue;
            }
            let entries = axis.len.checked_add(1)?;
            budget = budget.checked_sub(entries.checked_mul(std::mem::size_of::<usize>())?.checked_add(axis.len)?)?;
            let mut prefix = Vec::new();
            prefix.try_reserve_exact(entries).ok()?;
            prefix.push(0usize);
            for row in 0..axis.len {
                let allowed = axis.explicit.is_none_or(|a| a[row]) &&
                   axis.coords.is_none_or(|a| terms.iter().filter(|t| active(t)).all(|t| {
                       let Conjunct::Direct {op,constant,..}=*t else { unreachable!() };
                       match a[row] {
                          Coordinate::SqlNull => false,
                          Coordinate::Unknown => true,
                          Coordinate::Known(v) => v.may_pass(op,constant),
                       }
                   }));
                prefix.push(prefix[row]+usize::from(allowed));
            }
            out.push((axis.len,Some(prefix)));
        }
        Some(Self {axes: out})
    }
    pub(crate) fn into_masks(self) -> Vec<Option<Vec<bool>>> {
        self.axes.into_iter().map(|(_, p)| p.map(|p| p.windows(2).map(|w| w[1] > w[0]).collect())).collect()
    }
    /// Return true on malformed/ambiguous plans, letting the reader's existing
    /// validation decide what to do. Do not equate retrieval units with rows.
    pub fn may_contain_rows(&self, ranges: &[Range<usize>]) -> bool {
        if ranges.len()!=self.axes.len() ||
            self.axes.iter().zip(ranges).any(|((len,_),r)|r.start>r.end || r.end>*len)
        {return true;}
        self.axes.iter().zip(ranges).all(|((_,p),r)|
            !r.is_empty() && p.as_ref().is_none_or(|p| p[r.end]>p[r.start]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Coordinate::*;
    use Conjunct::*;
    use Value::*;
    fn term(axis:usize,op:Op,constant:Value)->Conjunct { Direct{axis,op,constant} }
    fn one(cols:&[Coordinate], t:Conjunct)->Vec<usize> {
        let kind=cols.iter().find_map(|x|if let Known(v)=x {Some(v.kind())}else{None});
        let axis=Axis{len:cols.len(),kind,coords:Some(cols),explicit:None};
        let p=Candidates::from_conjuncts(&[axis],&[t],1<<20).unwrap();
        (0..cols.len()).filter(|&i|p.may_contain_rows(&[i..i+1])).collect()
    }
    #[test] fn exact_integer_microsecond_and_float_boundaries() {
        let b=1u64<<53;
        assert_eq!(one(&[Known(U64(b+1)),Known(U64(b)),Known(U64(u64::MAX)),Known(U64(0)),SqlNull],
            term(0,Op::Gt,U64(b))),[0,2]);
        assert_eq!(one(&[Known(I64(i64::MIN)),Known(I64(i64::MAX)),Known(I64(0)),SqlNull],
            term(0,Op::Le,I64(0))),[0,2]);
        assert_eq!(one(&[Known(TimestampMicros(b as i64+1)),Known(TimestampMicros(b as i64+2)),
             Known(TimestampMicros(i64::MAX)),SqlNull], term(0,Op::Eq,TimestampMicros(b as i64+1))),[0,2]);
        assert_eq!(one(&[Known(F32(0.0)),Known(F32(-0.0)),Known(F32(f32::NAN)),
            Known(F32(1.0)),SqlNull,Unknown],term(0,Op::Eq,F32(-0.0))),[0,1,2,5]);
        // A lossy cross-type comparison must not narrow any known value.
        assert_eq!(one(&[Known(U64(b+1)),Known(U64(b)),Unknown,SqlNull],term(0,Op::Eq,F64(b as f64))),[0,1,2,3]);
        assert_eq!(one(&[SqlNull,Known(F64(0.0))],term(0,Op::Ge,F64(f64::INFINITY))),[0,1]);
        assert_eq!(one(&[SqlNull,Known(TimestampMicros(0))],term(0,Op::Lt,TimestampMicros(i64::MAX))),[0,1]);
    }
    #[test] fn irregular_descending_duplicate_and_non_aligned() {
        let x=[Known(I64(19)), Known(I64(11)), SqlNull, Known(I64(7)), Known(I64(9)),
               Known(I64(11)),Known(I64(0)),Known(I64(-1))];
        let y=[Known(I64(8)), Known(I64(4)), Known(I64(4)), Known(I64(0))];
        let t=[term(0,Op::Gt,I64(7)), term(0,Op::Le,I64(11)),term(1,Op::Eq,I64(4)),Unsupported];
        let explicit=[true,true,true,true,true,false,true,true];
        let a=[Axis{len:8,kind:Some(Kind::I64),coords:Some(&x),explicit:Some(&explicit)},
               Axis{len:4,kind:Some(Kind::I64),coords:Some(&y),explicit:None}];
        let p=Candidates::from_conjuncts(&a,&t,1<<20).unwrap();
        assert!(p.may_contain_rows(&[1..3,0..2]));
        assert!(p.may_contain_rows(&[3..5,2..4]));
        assert!(!p.may_contain_rows(&[5..8,1..3]));
        assert!(!p.may_contain_rows(&[7..8,1..3])); // short final work unit
        assert!(!p.may_contain_rows(&[1..3,3..4]));
        assert!(p.may_contain_rows(&[7..9,1..3])); // malformed -> fallback
        let single=Axis{len:8,kind:Some(Kind::I64),coords:Some(&x),explicit:None};
        let empty=Candidates::from_conjuncts(&[single],&[term(0,Op::Gt,I64(9)),term(0,Op::Lt,I64(9))],1<<20).unwrap();
        assert!(!empty.may_contain_rows(&[0..8]));
        assert_eq!(one(&x,term(0,Op::Eq,I64(0))),[6]); // valid zero versus NULL
    }
    #[test] fn unsupported_and_budget_fallback() {
        let cols=[Known(I32(12)),SqlNull];
        let axis=||Axis{len:2,kind:Some(Kind::I32),coords:Some(&cols),explicit:None};
        let invalid=Axis{len:1,kind:Some(Kind::I32),coords:Some(&cols),explicit:None};
        let t=[term(0,Op::Eq,I32(-1))];
        assert!(Candidates::from_conjuncts(&[invalid],&t,100).is_none());
        assert!(Candidates::from_conjuncts(&[axis()],&t,0).is_none());
        assert!(Candidates::from_conjuncts(&[axis()],&[Unsupported],0).unwrap().may_contain_rows(&[0..2]));
        let zero=Axis{len:0,kind:None,coords:Some(&[]),explicit:None};
        assert!(!Candidates::from_conjuncts(&[zero],&t,100).unwrap().may_contain_rows(&[0..0]));
    }

    #[test] fn exhaustive_window_oracle() {
        // Exact truth sets encoded independently of planner's comparisons.
        // Bit positions enumerate {-1,0,1}; fourth coordinate code means NULL.
        let ops=[Op::Eq,Op::Lt,Op::Le,Op::Gt,Op::Ge];
        let mut count=0usize;
        for code in 0..256 {
            let code_digits:Vec<usize>=(0..4).map(|k|(code>>(2*k))&3).collect();
            let cols:Vec<_>=code_digits.iter().map(|&v|if v==3 {SqlNull}else{Known(I8(v as i8-1))}).collect();
            for c in 0..3 {
                let bit=1u8<<c;
                let sets=[bit,bit-1,bit|(bit-1),7 & !((bit<<1)-1),7 & !(bit-1)];
                for (&op,&allowed) in ops.iter().zip(&sets) {
                    for mask in [0b1111,0b0000,0b0101,0b1010] {
                        let explicit:Vec<_>=(0..4).map(|i|mask&(1<<i)!=0).collect();
                        let axis=Axis{len:4,kind:Some(Kind::I8),coords:Some(&cols),explicit:Some(&explicit)};
                        let p=Candidates::from_conjuncts(&[axis],&[term(0,op,I8(c-1))],100).unwrap();
                        for start in 0..=4 {for end in start..=4 {
                            let expected=(start..end).any(|i|explicit[i] && code_digits[i]<3 &&
                                    allowed&(1<<code_digits[i])!=0);
                            assert_eq!(p.may_contain_rows(&[start..end]),expected);
                            count+=1;
                        }}
                    }
                }
            }
        }
        assert_eq!(count,230400);
        println!("single-axis eligible work units compared to exact integer oracle: {count}");
    }
}
