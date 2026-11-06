# -*- coding: utf-8 -*-
"""
Конвейер сборки Word-документа из blocks.json:
  1) render_docx.js — первый проход (оглавление без номеров страниц);
  2) LibreOffice → PDF; из закладок PDF берутся страницы заголовков;
  3) render_docx.js — второй проход (оглавление с номерами страниц, обновляемое поле Word);
  4) повторная проверка: номера страниц не должны сдвинуться;
  5) проверка схемой (validate.py навыка docx).

    python3 make_doc.py blocks.json out.docx [--keep-pdf]
"""
import glob
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RENDER = os.path.join(HERE, "render_docx.js")
# Необязательные помощники для сборки: каталог со скриптами soffice.py и validate.py задаётся переменной окружения DOCX_VALIDATOR_DIR.
# Без неё PDF делается командой soffice, а проверка готового .docx схемой OOXML пропускается.
SKILL = os.environ.get("DOCX_VALIDATOR_DIR") or None


def sh(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    return r


def node_env():
    env = dict(os.environ)
    root = sh(["npm", "root", "-g"]).stdout.strip()
    env["NODE_PATH"] = root
    return env


def render(blocks, out, pages=None):
    cmd = ["node", RENDER, blocks, out] + ([pages] if pages else [])
    r = sh(cmd, env=node_env())
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        raise SystemExit("render_docx.js завершился с ошибкой")
    return r.stdout.strip()


def to_pdf(docx, outdir):
    os.makedirs(outdir, exist_ok=True)
    if SKILL:
        r = sh([sys.executable, os.path.join(SKILL, "soffice.py"), "--headless", "--convert-to", "pdf", "--outdir", outdir, docx])
    else:
        r = sh(["soffice", "--headless", "--convert-to", "pdf", "--outdir", outdir, docx])
    pdf = os.path.join(outdir, os.path.splitext(os.path.basename(docx))[0] + ".pdf")
    if not os.path.exists(pdf):
        print(r.stdout, r.stderr)
        raise SystemExit("не удалось получить PDF")
    return pdf


def norm(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def heading_pages(pdf, headings):
    from pypdf import PdfReader
    rd = PdfReader(pdf)
    flat = []

    def walk(items):
        for it in items:
            if isinstance(it, list):
                walk(it)
            else:
                try:
                    flat.append((norm(it.title), rd.get_destination_page_number(it) + 1))
                except Exception:                                        # noqa: BLE001
                    pass
    walk(rd.outline)
    pages, j = {}, 0
    for h in headings:
        want = norm(h["text"])
        for k in range(j, len(flat)):
            if flat[k][0] == want:
                pages[h["bm"]] = flat[k][1]
                j = k + 1
                break
    return pages, len(rd.pages)


def main():
    blocks, out = sys.argv[1], sys.argv[2]
    keep_pdf = "--keep-pdf" in sys.argv
    tmp = os.path.join(os.path.dirname(os.path.abspath(out)), "_build")
    os.makedirs(tmp, exist_ok=True)
    first = os.path.join(tmp, "pass1.docx")
    print(render(blocks, first))
    pdf1 = to_pdf(first, tmp)
    heads = json.load(open(first + ".headings.json", encoding="utf-8"))
    pages, n = heading_pages(pdf1, heads)
    miss = [h["text"] for h in heads if h["bm"] not in pages]
    print(f"страниц в PDF: {n}; найдено страниц заголовков: {len(pages)}/{len(heads)}")
    if miss:
        print("не найдены в PDF:", miss[:8])
    pjson = os.path.join(tmp, "pages.json")
    json.dump(pages, open(pjson, "w", encoding="utf-8"), ensure_ascii=False)
    print(render(blocks, out, pjson))
    pdf2 = to_pdf(out, tmp)
    heads2 = json.load(open(out + ".headings.json", encoding="utf-8"))
    pages2, n2 = heading_pages(pdf2, heads2)
    moved = [h["text"] for h in heads2 if pages2.get(h["bm"]) != pages.get(h["bm"])]
    print(f"итоговых страниц: {n2}; сдвинулись заголовки: {len(moved)}")
    if moved:
        json.dump(pages2, open(pjson, "w", encoding="utf-8"), ensure_ascii=False)
        print(render(blocks, out, pjson))
        pdf2 = to_pdf(out, tmp)
    if SKILL:
        r = sh([sys.executable, os.path.join(SKILL, "validate.py"), out])
        print("validate:", (r.stdout + r.stderr).strip()[-600:])
    final_pdf = os.path.splitext(out)[0] + ".pdf"
    shutil.copy(pdf2, final_pdf)
    os.remove(out + ".headings.json")
    if not keep_pdf:
        os.remove(final_pdf)
    shutil.rmtree(tmp, ignore_errors=True)
    print("готово:", out)


if __name__ == "__main__":
    main()
