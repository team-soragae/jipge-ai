"""법령 파일을 조항으로 나누는 코드와 저장된 결과를 확인한다."""

import json

from app.domains.contract.law.split_law import OUTPUT, split_law
from evals.common.io import load_jsonl


def rtf(text: str) -> str:
    return "".join(c if ord(c) < 128 else f"\\u{ord(c)}?" for c in text)


def test_split_law_reads_doc(tmp_path):
    paragraphs = [
        "\\b 가상임대차법\\b0  ( 약칭: 가상법 )",
        "[시행 2026. 1. 2.] [법률 제1호, 2025. 10. 1., 제정]",
        "\\b 제1장 총칙\\b0",
        "\\b 제1조(목적)\\b0  이 법은 임대차(賃貸借)를 정한다. <개정 2020. 1. 1.>",
        "\\b 제2조\\b0  삭제 <2020. 1. 1.>",
        "\\b 제2조의2(기간)\\b0  ① 기간은 2년으로 한다.",
        "② 임차인은 제1항을 주장할 수 있다.",
        "\\b 부칙\\b0  <제1호, 2025. 10. 1.>",
        "\\b 제1조\\b0 (시행일) 공포한 날부터 시행한다.",
    ]
    path = tmp_path / "law.doc"
    path.write_text("{\\rtf1" + "\\par".join(rtf(p) for p in paragraphs) + "}", encoding="ascii")

    law, enforced, chunks, deleted = split_law(path)

    assert (law, enforced, deleted) == ("가상임대차법", "2026-01-02", ["제2조"])
    assert [c["article"] for c in chunks] == ["제1조", "제2조의2"]
    assert chunks[0]["text"] == "이 법은 임대차(賃貸借)를 정한다."
    assert chunks[0]["embed_text"] == "가상임대차법 제1조(목적)\n이 법은 임대차를 정한다."
    assert chunks[1]["text"] == "① 기간은 2년으로 한다.\n② 임차인은 제1항을 주장할 수 있다."


def test_eval_evidence_exists_in_chunks():
    chunks = json.loads(OUTPUT.read_text(encoding="utf-8"))
    texts = {f"{c['law_name']} {c['article']}": c["text"] for c in chunks}
    for case in load_jsonl("evals/contract/datasets/law_search.jsonl"):
        for gold, evidence in zip(case["gold"], case["evidence"], strict=True):
            assert evidence in texts[gold]
