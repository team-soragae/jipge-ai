"""법령 검색용 임베딩 모델을 같은 질문으로 비교한다 (Recall@5). (담당: 화영)

실행: uv run python -m evals.contract.run_law_search
키는 .env의 OPENAI_API_KEY, CONTRACT_GOOGLE_API_KEY를 쓴다. 키가 없는 모델은 건너뛴다.
"""

import argparse
import json
import math
import os
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

from evals.common.io import load_jsonl, save_result

DIM = 1536  # 세 모델 모두 같은 차원으로 맞춘다
TOP_K = 5
CHUNKS = Path("app/domains/contract/law/law_chunks.json")
DATASET = Path("evals/contract/datasets/law_search.jsonl")


def post(url, headers, body):
    """API를 호출하고 (응답, 걸린 초)를 돌려준다. 호출 제한에 걸리면 기다렸다 다시 한다."""
    data = json.dumps(body).encode()
    for attempt in range(5):
        req = urllib.request.Request(url, data, {"Content-Type": "application/json", **headers})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r), time.perf_counter() - start
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code in (429, 500, 503) and "insufficient_quota" not in detail and attempt < 4:
                wait = 15 * (attempt + 1)
                print(f"  잠시 대기 {wait}초 (HTTP {e.code})")
                time.sleep(wait)
                continue
            raise RuntimeError(f"HTTP {e.code}: {detail}") from None


def openai_embed(model):
    def embed(texts, is_query):
        res, sec = post(
            "https://api.openai.com/v1/embeddings",
            {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            {"model": model, "input": texts, "dimensions": DIM},
        )
        return [d["embedding"] for d in sorted(res["data"], key=lambda d: d["index"])], sec

    return embed


def gemini_embed(model):
    def embed(texts, is_query):
        task = "RETRIEVAL_QUERY" if is_query else "RETRIEVAL_DOCUMENT"
        res, sec = post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents",
            {"x-goog-api-key": os.environ["CONTRACT_GOOGLE_API_KEY"]},
            {
                "requests": [
                    {
                        "model": f"models/{model}",
                        "content": {"parts": [{"text": t}]},
                        "taskType": task,
                        "outputDimensionality": DIM,
                    }
                    for t in texts
                ]
            },
        )
        return [e["values"] for e in res["embeddings"]], sec

    return embed


MODELS = {
    "text-embedding-3-small": ("OPENAI_API_KEY", openai_embed("text-embedding-3-small")),
    "text-embedding-3-large": ("OPENAI_API_KEY", openai_embed("text-embedding-3-large")),
    "gemini-embedding-001": ("CONTRACT_GOOGLE_API_KEY", gemini_embed("gemini-embedding-001")),
}


def unit(v):
    size = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / size for x in v]


def search_by_embedding(embed, chunks, questions):
    """조항과 질문을 숫자로 바꾸고, 질문마다 가까운 순서로 조항 번호를 돌려준다."""
    docs = []
    for i in range(0, len(chunks), 50):
        vectors, _ = embed([c["embed_text"] for c in chunks[i : i + 50]], False)
        docs += [unit(v) for v in vectors]
    rankings, seconds = [], []
    for q in questions:
        vectors, sec = embed([q["question"]], True)
        qv = unit(vectors[0])
        scores = [sum(a * b for a, b in zip(qv, d, strict=True)) for d in docs]
        rankings.append(sorted(range(len(docs)), key=lambda i: -scores[i]))
        seconds.append(sec)
    return rankings, sum(seconds) / len(seconds)


def grams(text):
    return Counter(w[i : i + 2] for w in text.split() for i in range(max(len(w) - 1, 1)))


def search_by_keyword(chunks, questions):
    """비교 기준: 임베딩 없이 두 글자씩 겹치는 정도(BM25)로만 찾는다."""
    docs = [grams(c["embed_text"]) for c in chunks]
    sizes = [sum(d.values()) for d in docs]
    avg = sum(sizes) / len(sizes)
    df = Counter(g for d in docs for g in d)
    rankings = []
    start = time.perf_counter()
    for q in questions:
        scores = [
            sum(
                math.log(1 + (len(docs) - df[g] + 0.5) / (df[g] + 0.5))
                * d[g]
                * 2.5
                / (d[g] + 1.5 * (0.25 + 0.75 * n / avg))
                for g in grams(q["question"])
                if g in d
            )
            for d, n in zip(docs, sizes, strict=True)
        ]
        rankings.append(sorted(range(len(docs)), key=lambda i: -scores[i]))
    return rankings, (time.perf_counter() - start) / len(questions)


def recall(rankings, questions, names, k):
    """질문마다 '정답 조항 중 상위 k개에 들어온 비율'을 구해 평균 낸다."""
    each = [
        len(q["gold"] & {names[i] for i in r[:k]}) / len(q["gold"])
        for r, q in zip(rankings, questions, strict=True)
    ]
    return sum(each) / len(each), each


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", type=Path, default=Path(".env"), help="API 키가 든 .env 경로")
    ap.add_argument("--dataset", default=DATASET, help="질문 데이터셋 경로 (.jsonl)")
    ap.add_argument("--run-name", default="law_search", help="결과 파일에 붙일 실행 이름")
    args = ap.parse_args()
    if args.env.exists():
        for line in args.env.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key in ("OPENAI_API_KEY", "CONTRACT_GOOGLE_API_KEY"):
                value = value.split(" #")[0].strip().strip("\"'")
                if value:
                    os.environ[key] = value
    else:
        print(f"{args.env} 파일이 없습니다. 키가 필요 없는 키워드 검색만 실행합니다.")

    chunks = json.loads(CHUNKS.read_text(encoding="utf-8"))
    names = [f"{c['law_name']} {c['article']}" for c in chunks]
    questions = [{**q, "gold": set(q["gold"])} for q in load_jsonl(args.dataset)]
    for q in questions:
        if missing := q["gold"] - set(names):
            raise SystemExit(f"{q['id']}번 정답이 law_chunks.json에 없습니다: {missing}")
    print(f"조항 {len(chunks)}개, 질문 {len(questions)}개\n")

    lines = [
        f"| 모델 | Recall@{TOP_K} | Recall@3 | Recall@1 | 평균 시간(초) |",
        "| --- | --- | --- | --- | --- |",
    ]
    metrics, records = {}, []
    jobs = {"키워드 검색(비교 기준)": (None, None), **MODELS}
    for name, (key, embed) in jobs.items():
        if key and not os.environ.get(key):
            print(f"{name}: {key}가 없어 건너뜀")
            continue
        print(f"{name} 실행 중...")
        try:
            rankings, sec = (
                search_by_embedding(embed, chunks, questions)
                if embed
                else search_by_keyword(chunks, questions)
            )
        except (RuntimeError, OSError) as e:
            print(f"  실패: {e}")
            continue
        at_k, each = recall(rankings, questions, names, TOP_K)
        at_3, at_1 = (recall(rankings, questions, names, k)[0] for k in (3, 1))
        lines.append(f"| {name} | {at_k:.3f} | {at_3:.3f} | {at_1:.3f} | {sec:.3f} |")
        metrics[name] = {
            f"recall@{TOP_K}": at_k,
            "recall@3": at_3,
            "recall@1": at_1,
            "avg_seconds": sec,
        }
        for q, r, score in zip(questions, rankings, each, strict=True):
            records.append(
                {
                    "model": name,
                    "id": q["id"],
                    "question": q["question"],
                    "gold": sorted(q["gold"]),
                    "found": [names[i] for i in r[:TOP_K]],
                    f"recall@{TOP_K}": score,
                }
            )

    config = {"dataset": str(args.dataset), "chunks": len(chunks), "dimensions": DIM}
    out = save_result("contract", args.run_name, metrics, records, config=config)
    print("\n" + "\n".join(lines))
    for m in metrics:
        missed = [r for r in records if r["model"] == m and r[f"recall@{TOP_K}"] < 1]
        print(f"\n[{m}] 정답을 다 찾지 못한 질문 {len(missed)}개")
        for r in missed:
            print(f"- {r['id']}. {r['question']} (정답: {', '.join(r['gold'])})")
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
