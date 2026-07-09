"""Self-check for tag extraction: every query capture rule fires on a known
snippet, and all language queries compile. Run: python3 test_extract_tags.py"""

import repomap_server as r


def check_queries_compile():
    for _ext, (lang, q) in r.LANGUAGES.items():
        r._query_for(lang, q)  # raises on an unknown node type
    print(f"ok: all {len(r.LANGUAGES)} language queries compile")


TS_SNIPPET = b"""
import { Foo } from "./foo";
import Bar from "./bar";
import { a as b } from "./aliased";

export const CFG = { x: 1 };
export const LIST: number[] = [1, 2];
export type Mode = "on" | "off";
export interface Shape { n: number; }
export enum Color { Red, Green }

const arrow = (n: number) => n + 1;

export default class Widget extends Base {
  render(): void {}
}

function makeWidget(): Widget {
  return new Widget();
}

app.http("endpoint", { handler: myHandler });

async function myHandler(req) {
  return CFG;
}
"""


def _kinds(tags, role):
    return {t.kind for t in tags if t.role == role}


def _names(tags, role=None):
    return {t.name for t in tags if role is None or t.role == role}


def check_captures():
    tags = r.extract_tags(TS_SNIPPET, "typescript", r._TS_QUERY)
    defs, refs = _kinds(tags, "def"), _kinds(tags, "ref")

    # definition kinds
    assert "class" in defs, defs          # Widget (default export) + Base? Widget
    assert "function" in defs, defs       # makeWidget, myHandler, arrow
    assert "constant" in defs, defs       # CFG, LIST
    assert "type" in defs, defs           # Mode
    assert "interface" in defs, defs      # Shape
    assert "enum" in defs, defs           # Color

    # specific definition names present
    for name in ("Widget", "makeWidget", "myHandler", "CFG", "LIST", "Mode", "Shape", "Color"):
        assert name in _names(tags, "def"), f"missing def {name}: {_names(tags, 'def')}"

    # reference kinds
    assert "import" in refs, refs          # Foo, Bar (default), b
    assert "dynimport" not in defs         # dynimport is a ref, never a def
    assert "call" in refs, refs            # app.http member call + handler pair value

    # static imports captured (named + default + aliased)
    import_refs = {t.name for t in tags if t.kind == "import"}
    assert {"Foo", "Bar"} <= import_refs, import_refs

    # handler passed by reference in an object pair is captured as a call ref
    assert any(t.name == "myHandler" and t.role == "ref" for t in tags), \
        "handler pair-ref not captured"

    # class heritage reference
    assert any(t.name == "Base" and t.role == "ref" for t in tags), "extends ref missing"

    print("ok: extract_tags captures all definition and reference kinds")


def check_dynamic_import():
    src = b'const load = () => import("./feature/page");'
    tags = r.extract_tags(src, "typescript", r._TS_QUERY)
    dyn = [t for t in tags if t.kind == "dynimport"]
    assert dyn and dyn[0].role == "ref", tags
    assert dyn[0].name == "./feature/page", dyn[0].name
    print("ok: dynamic import() path captured as reference")


def check_js_query():
    # JS grammar path: class + extends heritage, no TS-only nodes
    src = b'export class A extends B {}\nnew A();\n'
    tags = r.extract_tags(src, "javascript", r._JS_QUERY)
    assert any(t.name == "A" and t.role == "def" for t in tags)
    assert any(t.name == "B" and t.role == "ref" for t in tags)
    print("ok: javascript query extracts class + heritage")


if __name__ == "__main__":
    check_queries_compile()
    check_captures()
    check_dynamic_import()
    check_js_query()
    print("all extract_tags checks passed")
