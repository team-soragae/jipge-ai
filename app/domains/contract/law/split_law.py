"""국가법령정보센터에서 받은 법령 파일(.doc)을 조항 단위로 나눠 JSON으로 저장한다.

실행: uv run python -m app.domains.contract.law.split_law <법령 파일들>
법령이 개정되면 새 파일을 받아 다시 실행한다. 결과는 law_chunks.json에 저장한다.
표준 라이브러리만 쓴다. 국가법령정보센터의 doc는 속이 RTF다.
"""

import argparse
import json
import re
from pathlib import Path

ARTICLE = re.compile(r"^(제\d+조(?:의\d+)?)\s*(?:\((.*)\))?$")
HEADING = re.compile(r"^제\d+(?:편|장|절|관)(?:의\d+)?\s")
HANJA = re.compile(r"\([\u3400-\u9fff\uf900-\ufaff\s,ㆍ·]+\)")
NOTE = re.compile(r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]")
ENFORCED = re.compile(r"\[시행 (\d{4})\. ?(\d{1,2})\. ?(\d{1,2})\.")


OUTPUT = Path(__file__).with_name("law_chunks.json")

# 법령 전체가 아니라 일부 조항만 쓰는 법 (OCR·위험분석 설계서 10.2절). 여기 없는 법은 전체를 쓴다.
SCOPE = {
    "민법": [*range(303, 320), *range(356, 373)],  # 전세권, 저당권
    # 신탁의 뜻, 등기, 강제집행 금지, 신탁재산, 수탁자 권한, 취소
    "신탁법": [2, 4, 22, 27, 31, 75, 76],
}


def clean_rtf(text):
    return re.sub(r"\\[a-z]+-?\d* ?|[{}\r\n]", "", text)


def read_rtf(path):
    """doc(RTF)에서 (문단의 굵은 첫머리, 문단 글)을 차례로 꺼낸다."""
    raw = path.read_bytes()
    while m := re.search(rb"\\bin(\d+) ?", raw):  # 그림 데이터 제거
        raw = raw[: m.start()] + raw[m.end() + int(m[1]) :]
    s = raw.decode("latin-1")
    s = re.sub(r"\\u(-?\d+) ?\??", lambda m: chr(int(m[1]) % 65536), s)
    while True:  # 머리글·바닥글·글꼴표 같은 { } 묶음 제거
        body = s[1:]
        shorter = re.sub(r"\{[^{}]*\}", "", body)
        if shorter == body:
            break
        s = s[0] + shorter
    for para in re.split(r"\\par(?![a-z])", s):
        bold = re.search(r"\\b (.*?)\\b0", para, re.S)
        yield clean_rtf(bold[1]) if bold else "", clean_rtf(para)


def in_scope(law, article):
    number = int(re.match(r"제(\d+)조", article)[1])
    return law not in SCOPE or number in SCOPE[law]


def split_law(path):
    if path.read_bytes()[:5] != b"{\\rtf":
        raise SystemExit(f"{path}: 국가법령정보센터에서 받은 .doc 파일이 아닙니다.")
    law, enforced, chunks, deleted, current = None, None, [], [], None

    for first, text in read_rtf(path):
        first, text = first.replace("\xa0", " ").strip(), text.replace("\xa0", " ")
        stripped = text.strip()
        if not stripped:
            continue
        if law is None:  # 첫 문단이 법령 이름
            law = re.sub(r"\s*\(\s*약칭.*", "", stripped)
            continue
        if enforced is None and (m := ENFORCED.search(stripped)):
            enforced = "{}-{:0>2}-{:0>2}".format(*m.groups())
            continue
        if re.match(r"^부\s*칙", stripped):  # 부칙은 검색 대상에서 뺀다
            break
        if m := ARTICLE.match(first):
            current = {"article": m[1], "title": m[2] or "", "lines": []}
            chunks.append(current)
            text = text.strip()[len(first) :]
        elif HEADING.match(stripped):
            current = None
            continue
        if current is not None:
            line = re.sub(r"\s+", " ", NOTE.sub("", text)).strip()
            if line:
                current["lines"].append(line)

    result = []
    for c in chunks:
        body = "\n".join(c["lines"])
        if not body or (body.startswith("삭제") and len(body) < 10):  # 삭제·이동된 조항
            deleted.append(c["article"])
            continue
        if not in_scope(law, c["article"]):
            continue
        label = f"{c['article']}({c['title']})" if c["title"] else c["article"]
        result.append(
            {
                "law_name": law,
                "article": c["article"],
                "title": c["title"],
                "effective_date": enforced,
                "url": f"https://www.law.go.kr/법령/{law.replace(' ', '')}/{c['article']}",
                "text": body,  # 사용자에게 보여 줄 원문
                "embed_text": f"{law} {label}\n{HANJA.sub('', body)}",  # 임베딩에 넣을 글
            }
        )
    return law, enforced, result, deleted


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=OUTPUT)
    args = ap.parse_args()
    everything = []
    for f in args.files:
        law, enforced, chunks, deleted = split_law(f)
        print(f"{law} (시행 {enforced}): {len(chunks)}개 조항, 삭제·이동 {len(deleted)}개 제외")
        everything += chunks
    args.output.write_text(
        json.dumps(everything, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"{args.output}에 {len(everything)}개 저장")


if __name__ == "__main__":
    main()
