#!/usr/bin/env python3
"""Stock P4 advisory-filter lifecycle regression. Emits correctness JSONL, not timing."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier

import duckdb
import numpy as np
import zarr

SETTINGS = {
    "default": None,
    "no_common_subplan": "SET disabled_optimizers='common_subplan'",
    "serializer_verification": "SET debug_verify_serializer=true",
}

# Expected SQL types from the frozen witness schema and aggregate signatures.
COORD_AND_VALUE = ("INTEGER", "USMALLINT")
CASE_TYPES = {
    "disjoint_aggregates_u4c": ("INTEGER", "HUGEINT"),
    "identical_aggregates": ("INTEGER", "HUGEINT"),
    "materialized_unrestricted_sibling": ("BIGINT",),
    "inlined_unrestricted_sibling": ("BIGINT",),
    "self_join": ("USMALLINT", "USMALLINT"),
    "filtered_column_not_projected": ("USMALLINT",),
    "serializer_u4c": ("BIGINT",),
}

def fixture(path):
    # Duplicate and nonmonotone coordinates; one valid zero and two missing values.
    g = zarr.open_group(path, mode="w-", zarr_format=3)
    g.create_array("x", data=np.array([11,7,9,7,15,0,-1,12], dtype="int32"),
                   chunks=(8,), dimension_names=("x",), compressors=None)
    g.create_array("value", data=np.array([30,40,50,0,65535,90,65535,110], dtype="uint16"),
                   chunks=(2,), dimension_names=("x",), compressors=None,
                   fill_value=65535, attributes={"_FillValue": 65535})
    zarr.consolidate_metadata(g.store)

def cases(f):
    seven = [(7,0),(7,40)]
    disjoint = seven + [(15,None)]
    return {
        "disjoint_union": (f"SELECT x,value FROM {f} WHERE x=7 UNION ALL SELECT x,value FROM {f} WHERE x=15 ORDER BY 1,2", disjoint),
        "disjoint_aggregates_u4c": (f"SELECT 0 AS arm,sum(value) FROM {f} WHERE x=7 UNION ALL SELECT 1,sum(value) FROM {f} WHERE x=15 ORDER BY 1", [(0,40),(1,None)]),
        "identical_aggregates": (f"SELECT 0 AS arm,sum(value) FROM {f} WHERE x=7 UNION ALL SELECT 1,sum(value) FROM {f} WHERE x=7 ORDER BY 1", [(0,40),(1,40)]),
        "materialized_cte": (f"WITH tmp AS MATERIALIZED (SELECT x,value FROM {f}) SELECT x,value FROM tmp WHERE x=7 UNION ALL SELECT x,value FROM tmp WHERE x=15 ORDER BY 1,2", disjoint),
        "inlined_cte": (f"WITH tmp AS NOT MATERIALIZED (SELECT x,value FROM {f}) SELECT x,value FROM tmp WHERE x=7 UNION ALL SELECT x,value FROM tmp WHERE x=15 ORDER BY 1,2", disjoint),
        "materialized_unrestricted_sibling": (f"WITH tmp AS MATERIALIZED (SELECT x,value FROM {f}) SELECT count(*) FROM tmp WHERE x=7 UNION ALL SELECT count(*) FROM tmp ORDER BY 1", [(2,),(8,)]),
        "inlined_unrestricted_sibling": (f"WITH tmp AS NOT MATERIALIZED (SELECT x,value FROM {f}) SELECT count(*) FROM tmp WHERE x=7 UNION ALL SELECT count(*) FROM tmp ORDER BY 1", [(2,),(8,)]),
        "repeated_offer_shape": (f"WITH tmp AS MATERIALIZED (SELECT x,value FROM {f} WHERE x<=12) SELECT x,value FROM tmp WHERE x=7 UNION ALL SELECT x,value FROM tmp WHERE x=7 ORDER BY 1,2", [(7,0),(7,0),(7,40),(7,40)]),
        "self_join": (f"SELECT a.value,b.value FROM {f} a CROSS JOIN {f} b WHERE a.x=7 AND b.x=15 ORDER BY 1,2", [(0,None),(40,None)]),
        "filtered_column_not_projected": (f"SELECT value FROM {f} WHERE x=7 ORDER BY value", [(0,),(40,)]),
        "serializer_u4c": (f"SELECT count(*) FROM {f} WHERE x=15", [(1,)]),
        "supported_with_residual": (f"SELECT x,value FROM {f} WHERE x BETWEEN 7 AND 15 AND coalesce(value, 0) <> 40 ORDER BY 1,2", [(7,0),(9,50),(11,30),(12,110),(15,None)]),
    }

@contextmanager
def connection(ext, settings=None):
    with duckdb.connect(config={"allow_unsigned_extensions": True, "threads": 2}) as c:
        assert c.execute("PRAGMA version").fetchone()[:2] == ("v2.0.1", "8d78114e90")
        c.load_extension(str(ext))
        if settings:
            c.execute(settings)
        yield c

def check(c, sql, expected, kinds=None):
    cur = c.execute(sql)
    schema = [(d[0], str(d[1])) for d in cur.description]
    actual = cur.fetchall()
    if kinds is not None:
        assert tuple(t for _, t in schema) == kinds, (sql, kinds, schema)
    if actual != expected:
        raise AssertionError((sql, expected, actual))
    return {"sql": sql, "schema": schema, "expected": expected, "actual": actual}

def prepared(c, f):
    c.execute(f"PREPARE changed AS SELECT x,value FROM {f} WHERE x=$1 ORDER BY 1,2")
    c.execute(f"PREPARE literal AS SELECT x,value FROM {f} WHERE x=7 ORDER BY 1,2")
    rows = {7:[(7,0),(7,40)], 15:[(15,None)], 100:[]}
    return [check(c,f"EXECUTE changed({x})",rows[x], COORD_AND_VALUE) for x in (7,15,7,100,15)] + [
        check(c, "EXECUTE literal", rows[7], COORD_AND_VALUE) for _ in range(3)]

def main(ext, temp):
    path = temp / "irregular.zarr"
    fixture(path)
    def scan(mode):
        source = str(path).replace("'", "''")
        opt = '' if mode is None else f", pruning := '{mode}'"
        return f"read_zarr_experimental('{source}'{opt})"
    total, schemas = 0, {}
    print(json.dumps({"extension_sha256": hashlib.sha256(ext.read_bytes()).hexdigest(),
                      "duckdb": duckdb.__version__}))
    old = os.environ.get("U4D_DIAGNOSTIC")
    os.environ["U4D_DIAGNOSTIC"] = "cell"  # Deliberately conflict with off and chunk
    try:
        for mode in ("off","chunk","cell"):
            f = scan(mode)
            for name, setting in SETTINGS.items():
                with connection(ext, setting) as c:
                    for case, (sql, expected) in cases(f).items():
                        checked = check(c, sql, expected, CASE_TYPES.get(case, COORD_AND_VALUE))
                        assert checked["schema"] == schemas.setdefault(case, checked["schema"])
                        plan = c.execute("EXPLAIN " + sql).fetchone()[1]
                        if case == "filtered_column_not_projected":
                            assert "FILTER" in plan.upper() and "x = 7" in plan, plan
                        print(json.dumps(dict(checked, case=case, mode=mode, setting=name, plan=plan)))
                        total += 1
                    for i, record in enumerate(prepared(c, f)):
                        key = f"prepared_{i}"
                        assert record["schema"] == schemas.setdefault(key, record["schema"])
                        print(json.dumps(dict(record, case=key, mode=mode, setting=name)))
                        total += 1
        # Explicit modes stay independent across connections.
        barrier = Barrier(2, timeout=30)

        def worker(n):
            with connection(ext) as c:
                barrier.wait()
                mode = ("off", "cell")[n]
                out = prepared(c, scan(mode))
                for i, record in enumerate(out):
                    assert record["schema"] == schemas[f"prepared_{i}"]
                return [dict(record, concurrent_connection=n, mode=mode) for record in out]
        with ThreadPoolExecutor(max_workers=2) as pool:
            for records in pool.map(worker, range(2)):
                for record in records:
                    print(json.dumps(record))
                    total += 1
    finally:
        if old is None:
            os.environ.pop("U4D_DIAGNOSTIC", None)
        else:
            os.environ["U4D_DIAGNOSTIC"] = old
    print(json.dumps({"status":"pass","exact_typed_executions":total}))

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("extension", type=Path, help="Built P4 zarrv2.duckdb_extension")
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="p4-advisory-") as work:
        main(args.extension.resolve(), Path(work))
