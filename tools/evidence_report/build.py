"""Create a local, static evidence viewer from an explicit review manifest.

No network requests, DB access, model calls or grading. The caller owns the
manifest and decides which files may be linked from the local review artifact.
"""
import argparse
import base64
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote


def inside(root, name):
    if not isinstance(name, str) or not name or "\\" in name or ":" in name:
        raise ValueError("证据路径必须是工作区内的相对文件名")
    p = Path(name)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError("不能链接工作区外的文件")
    src = (root / p).resolve()
    if not src.is_relative_to(root) or not src.is_file():
        raise ValueError("文件不存在或指向工作区外")
    return src


def render(manifest, root, dest):
    root = Path(root).resolve(strict=True)
    dest = Path(dest).absolute()
    if dest.suffix.lower() != ".html" or dest.is_symlink() or not dest.resolve().is_relative_to(root):
        raise ValueError("需在工作区内写入独立的 HTML 文件")
    template = Path(__file__).with_name("view.html")
    if template.resolve() == dest.resolve():
        raise ValueError("不能覆盖模板")
    doc = {k: manifest[k] for k in ("title", "time", "note", "rows", "calls")}
    ids = set()
    for r in doc["rows"]:
        if not r["id"] or r["id"] in ids:
            raise ValueError("每行需有唯一编号")
        ids.add(r["id"])
        if r.get("call") and r["call"] not in doc["calls"]:
            raise ValueError("找不到所引用的题目")
    links = {}
    for key, value in manifest.get("files", {}).items():
        src = inside(root, value)
        if src == dest.resolve():
            raise ValueError("不能用报告本身作为证据")
        links[key] = quote(os.path.relpath(src, dest.parent).replace(os.sep, "/"), safe="/")
    doc["links"] = links
    data = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = base64.b64encode(data.encode("utf-8")).decode("ascii")
    text = template.read_text(encoding="utf-8").replace("%%EVIDENCE%%", payload)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=dest.parent, encoding="utf-8", delete=False) as file:
            temp = Path(file.name)
            file.write(text)
        os.replace(temp, dest)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def main():
    ap = argparse.ArgumentParser(description="将已判定的本地记录整理为离线证据页")
    ap.add_argument("manifest", type=Path)
    ap.add_argument("dest", type=Path)
    ap.add_argument("--root", required=True, type=Path)
    args = ap.parse_args()
    render(json.loads(args.manifest.read_text(encoding="utf-8-sig")), args.root, args.dest)


if __name__ == "__main__":
    main()
