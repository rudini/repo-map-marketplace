"""Self-check for rank_tags graph behavior: reference edges, dynamic-import
edges, focus personalization, and the defines&references drop rule.
Run: python3 test_rank_tags.py"""

import repomap_server as r

Tag = r.Tag


def d(name, kind="constant", line=1):
    return Tag(name=name, role="def", kind=kind, line=line, signature=f"{kind} {name}")


def ref(name, kind="call"):
    return Tag(name=name, role="ref", kind=kind, line=1, signature="")


# Mini project:
#   entry.ts   imports appConfig, dynamically import()s ./page, calls helper
#   config.ts  defines appConfig            (reached via static import)
#   page.ts    defines class PageComp       (reached ONLY via dynamic import)
#   util.ts    defines helper               (reached via a call ref)
#   orphan.ts  defines ORPHAN               (never referenced -> dropped)
#   modA/modB  a disconnected referenced pair, far from entry
INDEX = {
    "entry.ts": [
        ref("appConfig", "import"),
        ref("./page", "dynimport"),
        ref("helper", "call"),
    ],
    "config.ts": [d("appConfig")],
    "page.ts": [d("PageComp", "class")],
    "util.ts": [d("helper", "function")],
    "orphan.ts": [d("ORPHAN")],
    "modA.ts": [d("M", "function")],
    "modB.ts": [ref("M", "import")],
}


def ranked_names(focus=None):
    out = r.rank_tags(INDEX, focus, None)
    return [tag.name for _rel, tag in out]


def check_reference_edge():
    names = ranked_names()
    assert "appConfig" in names, "static-import-referenced def missing"
    assert "helper" in names, "call-referenced def missing"
    print("ok: import and call references keep their target defs")


def check_dynamic_import_edge():
    names = ranked_names()
    assert "PageComp" in names, "def reached only via dynamic import() was dropped"
    print("ok: dynamic import() surfaces the imported module's def")


def check_unreferenced_dropped():
    names = ranked_names()
    assert "ORPHAN" not in names, "unreferenced def should be dropped (defines & references)"
    print("ok: never-referenced def is dropped")


def check_focus_personalization():
    # Focus on entry.ts: its neighbours (config, page, util) must outrank the
    # disconnected modA/modB component.
    out = r.rank_tags(INDEX, ["entry.ts"], None)
    order = [tag.name for _rel, tag in out]
    for near in ("appConfig", "PageComp", "helper"):
        assert near in order, f"{near} missing under focus"
        if "M" in order:
            assert order.index(near) < order.index("M"), \
                f"{near} should outrank disconnected M under focus on entry.ts"
    print("ok: focus_files personalization ranks the focused file's graph higher")


def check_return_shape():
    out = r.rank_tags(INDEX, None, None)
    assert isinstance(out, list) and out, "expected non-empty list"
    rel, tag = out[0]
    assert isinstance(rel, str) and isinstance(tag, Tag), out[0]
    print("ok: rank_tags returns list[(rel, Tag)]")


if __name__ == "__main__":
    check_reference_edge()
    check_dynamic_import_edge()
    check_unreferenced_dropped()
    check_focus_personalization()
    check_return_shape()
    print("all rank_tags checks passed")
