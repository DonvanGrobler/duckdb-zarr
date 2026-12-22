/// Signed 384-bit integer in units of 2^-149. Float32 terms occupy fewer
/// than 278 bits signed; even i64::MAX logical cells fit comfortably.
#[derive(Clone, Copy, Default)]
#[repr(C)]
pub struct ExactF32 { pub a: [u64; 6], pub flags: u64 }
impl ExactF32 {
    pub fn push(&mut self, v: f32) {
        let b = v.to_bits();
        let e = (b >> 23) & 255;
        let mut s = (b & 0x7f_ffff) as u64;
        if e == 255 {
            self.flags |= if s != 0 { 4 } else if b >> 31 == 0 { 1 } else { 2 };
            return;
        }
        if e != 0 { s |= 1 << 23; }
        if s == 0 { return; }
        let shift = e.saturating_sub(1) as usize;
        let i = shift / 64;
        let r = shift % 64;
        let lo = s << r;
        let hi = if r == 0 { 0 } else { s >> (64-r) };
        let neg = b >> 31 != 0;
        let op = |x: u64, y: u64| if neg { x.overflowing_sub(y) } else { x.overflowing_add(y) };
        let (x, c) = op(self.a[i], lo);
        self.a[i] = x;
        let (x, c1) = op(self.a[i+1], hi);
        let (x, c2) = op(x, c as u64);
        self.a[i+1] = x;
        let mut c = c1 || c2;
        for l in &mut self.a[i+2..] {
            if !c { break; }
            (*l, c) = op(*l, 1);
        }
    }
    pub fn merge(&mut self, o: Self) {
        self.flags |= o.flags;
        let mut c = false;
        for (x,y) in self.a.iter_mut().zip(o.a) {
            let (v,c1) = x.overflowing_add(y);
            let (v,c2) = v.overflowing_add(c as u64);
            *x = v;
            c = c1 || c2;
        }
    }
    pub fn finish(self) -> f64 {
        if self.flags & 4 != 0 || self.flags & 3 == 3 { return f64::NAN; }
        if self.flags & 1 != 0 { return f64::INFINITY; }
        if self.flags & 2 != 0 { return f64::NEG_INFINITY; }
        let mut a = self.a;
        let neg = a[5] >> 63 != 0;
        if neg {
            let mut c = true;
            for x in &mut a { (*x,c)=(!*x).overflowing_add(c as u64); }
        }
        let Some(top) = a.iter().rposition(|&x| x != 0) else { return 0.0; };
        let bit = top*64+63-a[top].leading_zeros() as usize;
        let shift = bit.saturating_sub(52);
        let i = shift/64;
        let r = shift%64;
        let mut s = (a[i]>>r) | if r==0 || i==5 { 0 } else { a[i+1]<<(64-r) };
        if shift>0 {
            let k=(shift-1)/64;
            let r=(shift-1)%64;
            let guard=(a[k]>>r)&1!=0;
            let sticky=a[k]&((1u64<<r)-1)!=0 || a[..k].iter().any(|&v|v!=0);
            if guard && (sticky || s&1!=0) { s+=1; }
        }
        let v=s as f64*f64::from_bits(((shift as i32-149+1023) as u64)<<52);
        if neg {-v} else {v}
    }
}

use duckdb::ffi::*;
#[repr(C)]
struct Agg { sum: ExactF32, seen: bool }
fn checked_merge(a:&mut ExactF32,b:ExactF32)->bool {
    let an=a.a[5]>>63;
    let bn=b.a[5]>>63;
    a.merge(b);
    an != bn || a.a[5]>>63 == an
}
unsafe extern "C" fn size(_:duckdb_function_info)->idx_t { std::mem::size_of::<Agg>() as idx_t }
unsafe extern "C" fn init(_:duckdb_function_info,p:duckdb_aggregate_state) {
    unsafe { p.cast::<Agg>().write(Agg{sum:ExactF32::default(),seen:false}); }
}
unsafe extern "C" fn update(info:duckdb_function_info,input:duckdb_data_chunk,states:*mut duckdb_aggregate_state) {
    unsafe {
        let v=duckdb_data_chunk_get_vector(input,0);
        let vals=duckdb_vector_get_data(v).cast::<duckdb_string_t>();
        let valid=duckdb_vector_get_validity(v);
        for i in 0..duckdb_data_chunk_get_size(input) {
            if !valid.is_null() && !duckdb_validity_row_is_valid(valid,i) { continue; }
            let p=vals.add(i as usize);
            if duckdb_string_t_length(*p)!=56 {
                duckdb_aggregate_function_set_error(info,c"invalid b5b_sum partial_exact blob".as_ptr()); return;
            }
            let bytes=std::slice::from_raw_parts(duckdb_string_t_data(p).cast::<u8>(),56);
            let mut x=ExactF32::default();
            for j in 0..7 {
                let v=u64::from_le_bytes(bytes[j*8..j*8+8].try_into().unwrap());
                if j<6 {x.a[j]=v;} else {x.flags=v;}
            }
            // Protocol is for states from the reducer only. Require a possible
            // sign extension above bit 340, and reject checked merge overflow.
            let hi=x.a[5]>>21;
            if x.flags>7 || (hi!=0 && hi!=(u64::MAX>>21)) {
                duckdb_aggregate_function_set_error(info,c"invalid b5b_sum state".as_ptr()); return;
            }
            let a=&mut *(*states.add(i as usize)).cast::<Agg>();
            if !checked_merge(&mut a.sum,x) {
                duckdb_aggregate_function_set_error(info,c"b5b_sum accumulator overflow".as_ptr()); return;
            }
            a.seen=true;
        }
    }
}
unsafe extern "C" fn combine(info:duckdb_function_info,src:*mut duckdb_aggregate_state,dst:*mut duckdb_aggregate_state,n:idx_t) {
    unsafe {
        for i in 0..n as usize {
            let a=(*src.add(i)).cast::<Agg>();
            let b=(*dst.add(i)).cast::<Agg>();
            let s=(*a).sum; let seen=(*a).seen;
            if !checked_merge(&mut (*b).sum,s) {
                duckdb_aggregate_function_set_error(info,c"b5b_sum accumulator overflow".as_ptr()); return;
            }
            (*b).seen|=seen;
        }
    }
}
unsafe extern "C" fn finalize(_:duckdb_function_info,src:*mut duckdb_aggregate_state,out:duckdb_vector,n:idx_t,off:idx_t) {
    unsafe {
        duckdb_vector_ensure_validity_writable(out);
        let valid=duckdb_vector_get_validity(out);
        let vals=duckdb_vector_get_data(out).cast::<f64>();
        for i in 0..n {
            let a=&*(*src.add(i as usize)).cast::<Agg>();
            duckdb_validity_set_row_validity(valid,off+i,a.seen);
            if a.seen {*vals.add((off+i)as usize)=a.sum.finish();}
        }
    }
}
pub unsafe fn register(db:duckdb_database)->bool {
    unsafe {
        let mut con=std::ptr::null_mut();
        if duckdb_connect(db,&mut con)!=duckdb_state_DuckDBSuccess {return false;}
        let mut f=duckdb_create_aggregate_function();
        duckdb_aggregate_function_set_name(f,c"b5b_sum".as_ptr());
        let mut t=duckdb_create_logical_type(DUCKDB_TYPE_DUCKDB_TYPE_BLOB);
        duckdb_aggregate_function_add_parameter(f,t);duckdb_destroy_logical_type(&mut t);
        t=duckdb_create_logical_type(DUCKDB_TYPE_DUCKDB_TYPE_DOUBLE);
        duckdb_aggregate_function_set_return_type(f,t);duckdb_destroy_logical_type(&mut t);
        duckdb_aggregate_function_set_functions(f,Some(size),Some(init),Some(update),Some(combine),Some(finalize));
        duckdb_aggregate_function_set_special_handling(f);
        let ok=duckdb_register_aggregate_function(con,f)==duckdb_state_DuckDBSuccess;
        duckdb_destroy_aggregate_function(&mut f); duckdb_disconnect(&mut con);
        ok
    }
}
