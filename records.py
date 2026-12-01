"""학습 진행 상태 · 학생 제출/기록 파일 · 교사용 집계 (화면과 분리해 테스트할 수 있게 둡니다).

서버에는 아무것도 저장하지 않습니다. 학생이 내려받는 제출 파일 끝에는 교사용 집계 화면이 읽는 요약(JSON)이 들어갑니다.
요약에는 이름이 없고, 제출 번호(선택)와 점검 상태, 답안만 담깁니다.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from grading import (KIND_CLUES, LEVEL_OK, ST_CHECK, ST_LACK, CheckResult, Item, ReviewCard)

KST = timezone(timedelta(hours=9))
STAGES = ["자료 확인", "답안 작성", "점검", "수정", "성찰"]
JSON_BEGIN = "<<<EDUAPP-DATA-BEGIN>>>"
JSON_END = "<<<EDUAPP-DATA-END>>>"
FORMAT_VERSION = 1
MAX_FILE_BYTES = 300_000
_NUMBER_OK = re.compile(r"^[0-9A-Za-z\-]{0,12}$")


# ================================================================== 진행 상태
def new_state() -> dict:
    """한 문항의 학습 상태. checks: 점검 기록, help: 요소별 도움말 단계, compare/reflect/review: 학생이 직접 고른 값."""
    return {"checks": [], "help": {}, "compare": {}, "reflect": {"q1": "", "q2": [], "q3": ""},
            "review": {}, "prior": []}


def add_check(state: dict, answer: str, result: CheckResult) -> None:
    state["checks"].append({
        "answer": answer.strip(),
        "levels": result.levels(),
        "statuses": {e.code: e.status for e in result.elements},
    })


def n_checks(state: dict) -> int:
    return len(state["checks"])


def n_revisions(state: dict) -> int:
    """답안이 바뀐 채로 다시 점검한 횟수. 같은 답안을 다시 점검한 것은 수정으로 세지 않는다."""
    c = state["checks"]
    return sum(1 for i in range(1, len(c)) if c[i]["answer"] != c[i - 1]["answer"])


def is_unlocked(state: dict, item: Item) -> bool:
    """모범 답안 공개 조건: 점검과 수정을 각각 정한 횟수 이상 했는가."""
    return n_checks(state) >= item.unlock_checks and n_revisions(state) >= item.unlock_revisions


def is_stale(state: dict, answer: str) -> bool:
    """마지막 점검 뒤에 답안이 바뀌었는가(점검 결과가 현재 답안의 것이 아님)."""
    return bool(state["checks"]) and state["checks"][-1]["answer"] != (answer or "").strip()


def reflected(state: dict) -> bool:
    r = state["reflect"]
    return bool(r["q1"].strip() or r["q2"] or r["q3"].strip())


def current_stage(state: dict, answer: str, unlocked: bool) -> int:
    """1 자료 확인 / 2 답안 작성 / 3 점검 / 4 수정 / 5 성찰 (단계 표시용, 1부터)."""
    if n_checks(state) == 0:
        return 2 if (answer or "").strip() else 1
    if unlocked and reflected(state):
        return 5
    if n_revisions(state) >= 1:
        return 4
    return 3


def improved_codes(prev_levels: dict | None, levels: dict) -> list[str]:
    if not prev_levels:
        return []
    return [c for c, lv in levels.items() if lv > prev_levels.get(c, lv)]


def weak_codes(state: dict) -> list[str]:
    """가장 최근 점검에서 아직 충분하지 않은 요소(수준이 최고가 아닌 요소)."""
    if not state["checks"]:
        return []
    return [c for c, lv in state["checks"][-1]["levels"].items() if lv < LEVEL_OK]


def review_cards_for(item: Item, codes: list[str]) -> list[ReviewCard]:
    return [r for r in item.reviews if any(c in codes for c in r.codes)]


def help_used(state: dict) -> dict:
    return {c: n for c, n in state["help"].items() if n}


# ================================================================== 파일 이름·검사
def number_is_valid(number: str) -> bool:
    """제출 번호는 숫자·영문·하이픈만 허용합니다(이름 입력 방지)."""
    return bool(_NUMBER_OK.match((number or "").strip()))


def safe_filename(item: Item, number: str) -> str:
    base = re.sub(r"[^0-9A-Za-z가-힣_\-]", "", item.id) or "답안"
    return f"{base}_{(number or '').strip() or '번호없음'}.txt"


def record_filename(item: Item) -> str:
    base = re.sub(r"[^0-9A-Za-z가-힣_\-]", "", item.id) or "기록"
    return f"학습기록_{base}.json"


def _now(now):
    return now or datetime.now(KST)


# ================================================================== 제출 파일
def _final(result: CheckResult | None) -> dict:
    return {} if result is None else {e.code: {"status": e.status, "level": e.level} for e in result.elements}


def build_payload(item: Item, answer: str, number: str, state: dict, result: CheckResult | None,
                  selfcheck: dict, stale: bool) -> dict:
    return {
        "v": FORMAT_VERSION, "kind": "submission", "item": item.id, "number": (number or "").strip(),
        "answer": (answer or "").strip(),
        "checks": n_checks(state), "revisions": n_revisions(state),
        "final": _final(result),
        "stale": bool(stale),     # True면 final은 마지막 점검 때의 답안 기준이며 현재 답안과 다름
        "history": [c["levels"] for c in state["checks"]],
        "help": help_used(state),
        "selfcheck": {k: bool(v) for k, v in selfcheck.items()},
        "compare": {k: v for k, v in state["compare"].items() if v},
        "reflect": state["reflect"],
        "copied": bool(result.copied) if result is not None else False,
    }


def build_submission(item: Item, answer: str, number: str, state: dict, result: CheckResult | None,
                     selfcheck: dict, now: datetime | None = None) -> bytes:
    """제출 파일(.txt, UTF-8 BOM) 내용을 만듭니다. 마지막 점검 뒤 답안을 고쳤다면 파일에 그렇게 적습니다."""
    now = _now(now)
    stale = is_stale(state, answer)
    lines = [
        f"[문항] {item.title}", f"[제출 번호] {(number or '').strip() or '(없음)'}",
        f"[작성 일시] {now.strftime('%Y-%m-%d %H:%M')} (한국 시간)", "",
        "[내 답안]", (answer or "").strip(), "",
        f"[답안 글자 수] {len((answer or '').strip())}자 (공백 포함)",
        f"[점검 {n_checks(state)}회 · 고쳐 쓴 횟수 {n_revisions(state)}회]", "",
        "※ 아래 점검 결과는 학습 참고용이며 점수가 아닙니다. 평가는 선생님이 합니다.",
        "※ 프로그램은 낱말과 문장 모양만 살펴봐서 글의 뜻은 판단하지 못합니다.",
    ]
    if result is None:
        lines.append("(점검하기를 누르지 않았습니다.)")
    else:
        if stale:
            lines.append("(마지막 점검 뒤에 답안을 고쳤습니다. 아래 결과는 고치기 전 답안 기준입니다.)")
        lines += ["", "[자동 점검 결과 - 마지막 점검 기준]"]
        lines += [f"- {e.code}. {e.name}: {e.status} — {e.headline}" for e in result.elements]
        if result.notes:
            lines += ["", "[안내 메시지]"] + [f"- {n}" for n in result.notes]
        lines += ["", "[스스로 확인한 항목]"]
        lines += [f"- {e.code}. {e.name}: {'확인함' if selfcheck.get(e.code) else '확인 안 함'}"
                  for e in result.elements if e.question]
    if any(state["compare"].values()):
        names = {e.code: e.name for e in item.elements}
        lines += ["", "[모범 답안과 견준 결과 (학생이 직접 고름)]"]
        lines += [f"- {c}. {names.get(c, c)}: {v}" for c, v in state["compare"].items() if v]
    r = state["reflect"]
    if reflected(state):
        lines += ["", "[성찰]", f"1. 좋아진 점: {r['q1'].strip() or '(쓰지 않음)'}",
                  f"2. 아직 어려운 부분: {', '.join(r['q2']) or '(고르지 않음)'}",
                  f"3. 다음에 해 볼 것: {r['q3'].strip() or '(쓰지 않음)'}"]
    payload = build_payload(item, answer, number, state, result, selfcheck, stale)
    lines += ["", "──── 아래는 선생님의 집계 화면이 읽는 부분이에요. 고치지 마세요. ────",
              JSON_BEGIN, json.dumps(payload, ensure_ascii=False), JSON_END]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def parse_submission(raw: bytes | str) -> dict:
    """제출 파일에서 요약(JSON)을 읽습니다. 형식이 맞지 않으면 ValueError(교사용 안내문)."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("파일이 너무 커요.")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("글자 형식(UTF-8)이 맞지 않아요.")
    else:
        text = raw
    m = re.search(re.escape(JSON_BEGIN) + r"\s*(.*?)\s*" + re.escape(JSON_END), text, re.S)
    if not m:
        raise ValueError("집계용 요약 부분이 없어요. 앱에서 내려받은 원본 파일이 맞는지 확인해 주세요.")
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        raise ValueError("집계용 요약 부분이 손상됐어요.")
    if not isinstance(data, dict) or data.get("kind") != "submission" or data.get("v") != FORMAT_VERSION:
        raise ValueError("지원하지 않는 파일 형식이에요.")
    for key, typ in (("item", str), ("answer", str), ("final", dict), ("checks", int), ("revisions", int)):
        if not isinstance(data.get(key), typ):
            raise ValueError(f"요약의 '{key}' 값이 올바르지 않아요.")
    return data


# ================================================================== 학습 기록 파일
def build_session(state: dict, result: CheckResult | None, now: datetime | None = None) -> dict:
    return {"saved": _now(now).strftime("%Y-%m-%d %H:%M"), "checks": n_checks(state),
            "revisions": n_revisions(state), "final": _final(result),
            "history": [c["levels"] for c in state["checks"]], "help": help_used(state)}


def build_record(item: Item, state: dict, result: CheckResult | None, now: datetime | None = None) -> bytes:
    """이전에 불러온 회차 + 이번 회차를 학습 기록 파일(JSON)로 만듭니다. 답안 원문은 담지 않습니다."""
    sessions = list(state["prior"])
    if state["checks"]:
        sessions.append(build_session(state, result, now))
    data = {"v": FORMAT_VERSION, "kind": "record", "item": item.id, "sessions": sessions}
    return json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")


def parse_record(raw: bytes, item: Item) -> list[dict]:
    """학습 기록 파일을 읽어 이전 회차 목록을 돌려줍니다. 문제가 있으면 ValueError."""
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("파일이 너무 커요.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("기록 파일을 읽을 수 없어요. 앱에서 저장한 학습 기록 파일이 맞는지 확인해 주세요.")
    if not isinstance(data, dict) or data.get("kind") != "record" or data.get("v") != FORMAT_VERSION:
        raise ValueError("학습 기록 파일이 아니에요.")
    if data.get("item") != item.id:
        raise ValueError("다른 문항의 기록이에요.")
    sessions = data.get("sessions")
    if not isinstance(sessions, list):
        raise ValueError("기록 내용이 올바르지 않아요.")
    codes = {e.code for e in item.elements}
    clean = []
    for s in sessions[-50:]:
        if not isinstance(s, dict) or not isinstance(s.get("final"), dict):
            raise ValueError("기록 내용이 올바르지 않아요.")
        clean.append({
            "saved": str(s.get("saved", ""))[:20],
            "checks": s["checks"] if isinstance(s.get("checks"), int) else 0,
            "revisions": s["revisions"] if isinstance(s.get("revisions"), int) else 0,
            "final": {c: v for c, v in s["final"].items()
                      if c in codes and isinstance(v, dict) and isinstance(v.get("level"), int)},
            "history": [h for h in s.get("history", []) if isinstance(h, dict)][:50],
            "help": {c: n for c, n in (s.get("help") or {}).items() if c in codes and isinstance(n, int)},
        })
    return clean


# ================================================================== 교사용 집계
def load_files(files: list[tuple[str, bytes]], item: Item) -> tuple[list[dict], list[str], list[str]]:
    """(파일명, 내용) 목록 → (읽은 제출 목록, 오류 안내, 경고 안내)."""
    subs, errors, warnings = [], [], []
    seen: dict[str, str] = {}
    for name, raw in files:
        try:
            data = parse_submission(raw)
        except ValueError as e:
            errors.append(f"{name}: {e}")
            continue
        if data["item"] != item.id:
            errors.append(f"{name}: 다른 문항({data['item']})의 파일이에요.")
            continue
        data["_file"] = name
        num = str(data.get("number", "")).strip()
        if num and num in seen:
            warnings.append(f"제출 번호 {num}이(가) 중복돼요: {seen[num]}, {name}")
        if num:
            seen[num] = name
        subs.append(data)
    return subs, errors, warnings


def aggregate(subs: list[dict], item: Item) -> dict:
    n = len(subs)
    per_element = {}
    for el in item.elements:
        statuses, lacking = Counter(), 0
        for s in subs:
            f = s["final"].get(el.code)
            if not f:
                statuses["점검 안 함"] += 1
                lacking += 1
                continue
            statuses[f.get("status", "")] += 1
            if f.get("level", 0) < LEVEL_OK:
                lacking += 1
        per_element[el.code] = {"name": el.name, "weight": el.weight, "kind": el.kind,
                                "statuses": dict(statuses), "lacking": lacking}
    ranking = sorted(per_element.items(), key=lambda kv: -kv[1]["lacking"])

    def avg(key):
        return round(sum(s[key] for s in subs) / n, 1) if n else 0

    return {"n": n, "per_element": per_element,
            "ranking": [(c, v["name"], v["lacking"]) for c, v in ranking],
            "avg_checks": avg("checks"), "avg_revisions": avg("revisions"),
            "help_users": sum(1 for s in subs if s.get("help")),
            "copied": sum(1 for s in subs if s.get("copied")),
            "stale": sum(1 for s in subs if s.get("stale")),
            "no_check": sum(1 for s in subs if s["checks"] == 0)}


def student_rows(subs: list[dict], item: Item) -> list[dict]:
    rows = []
    for s in subs:
        row = {"제출 번호": s.get("number") or "(없음)", "점검": s["checks"], "수정": s["revisions"]}
        for el in item.elements:
            f = s["final"].get(el.code)
            row[el.code] = f["status"] if f else "-"
        row["도움말"] = sum(s.get("help", {}).values())
        row["지문 옮김"] = "예" if s.get("copied") else ""
        row["마지막 점검 뒤 수정"] = "예" if s.get("stale") else ""
        rows.append(row)
    return rows


def needs_review(subs: list[dict], item: Item) -> list[dict]:
    """교사가 먼저 읽어 볼 답안(프로그램이 부족으로 본 요소가 있거나, 문장·단어 확인이 필요하거나, 지문을 옮긴 제출)."""
    out = []
    for s in subs:
        reasons = []
        for el in item.elements:
            f = s["final"].get(el.code, {})
            if f.get("status") == ST_LACK:
                reasons.append(f"{el.code} 아직 부족")
            elif f.get("status") == ST_CHECK and el.kind != KIND_CLUES:
                reasons.append(f"{el.code} 확인 필요")
        if s.get("copied"):
            reasons.append("지문 문장 옮김")
        if s["checks"] == 0:
            reasons.append("점검 안 함")
        if reasons:
            out.append({"number": s.get("number") or "(없음)", "reasons": reasons, "answer": s["answer"]})
    return out
