"""문항 데이터 검사와 답안 점검 로직 (외부 AI 없이 규칙으로만 동작, 여러 문항에서 재사용).

원칙
- 프로그램이 판단할 수 있는 조건(단어 개수, 문장 끝맺음)만 '충족 / 아직 부족'으로 알려 줍니다.
- 의미 분석이 필요한 조건(범위 서술, 관점 추론)은 낱말 '단서'만 확인하고 항상 '확인 필요'로 둡니다.
- 점수는 계산하지 않습니다.
- 낱말 단서가 있어도 의미가 맞다는 뜻이 아니며, 단서가 없어도 틀렸다는 뜻이 아닙니다(표현이 다를 수 있음).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ST_OK = "충족"
ST_CHECK = "확인 필요"
ST_LACK = "아직 부족"
LEVEL_LACK, LEVEL_CHECK, LEVEL_OK = 0, 1, 2

KIND_WORDS = "단어찾기"
KIND_CLUES = "내용단서"
KIND_SENTENCES = "문장형식"
KINDS = (KIND_WORDS, KIND_CLUES, KIND_SENTENCES)

WORD_OK, WORD_GENERIC, WORD_CHECK, WORD_NO = "인정", "일반어", "확인필요", "불인정"
WORD_KINDS = (WORD_OK, WORD_GENERIC, WORD_CHECK, WORD_NO)

LIMITATION_NOTE = ("이 점검은 낱말과 문장 모양만 살펴보는 프로그램이 해요. 글의 뜻이 맞는지는 판단하지 못해서 "
                   "‘확인 필요’로 남기고, 최종 평가는 선생님이 해요.")


# ================================================================== 데이터 구조
@dataclass
class Element:
    code: str
    condition_no: int
    name: str
    kind: str
    clue_groups: list[list[str]]
    need: int
    question: str
    hint: str
    weight: float
    ignore_quoted: bool = False


@dataclass
class ReviewCard:
    codes: list[str]
    title: str
    concept: str
    example: str
    question: str
    options: list[str]
    answer: int          # 1부터 시작
    explanation: str


@dataclass
class Item:
    id: str
    title: str
    subject: str
    standard: str
    prompt: str
    max_score: float
    notice: str
    materials: list[tuple[str, str]]
    conditions: list[tuple[int, str]]
    words: dict[str, list[list[str]]]
    elements: list[Element]
    misconceptions: list[tuple[list[str], str]] = field(default_factory=list)
    negative: dict = field(default_factory=dict)
    overclaim: dict = field(default_factory=dict)
    model_full: str = ""
    model_points: dict[str, str] = field(default_factory=dict)
    help: dict[str, list[str]] = field(default_factory=dict)
    reviews: list[ReviewCard] = field(default_factory=list)
    unlock_checks: int = 1
    unlock_revisions: int = 1


class ItemDataError(Exception):
    """문항 데이터에 문제가 있을 때 발생합니다. problems에 교사용 안내문이 담깁니다."""

    def __init__(self, item_id: str, problems: list[str]):
        self.item_id = item_id
        self.problems = list(problems)
        super().__init__(f"{item_id}: " + " / ".join(self.problems))


@dataclass
class ElementResult:
    code: str
    name: str
    condition_no: int
    status: str
    level: int
    headline: str
    detail: str = ""
    hint: str = ""
    question: str = ""


@dataclass
class CheckResult:
    elements: list[ElementResult]
    notes: list[str] = field(default_factory=list)
    pii: bool = False
    copied: bool = False

    def counts(self) -> dict[str, int]:
        c = {ST_OK: 0, ST_CHECK: 0, ST_LACK: 0}
        for e in self.elements:
            c[e.status] += 1
        return c

    def levels(self) -> dict[str, int]:
        return {e.code: e.level for e in self.elements}


# ================================================================== 문항 데이터 검사
def _is_str_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


def build_item(raw: dict) -> Item:
    """data.py의 문항 한 덩어리를 검사하고 Item으로 바꿉니다. 문제가 있으면 ItemDataError."""
    if not isinstance(raw, dict):
        raise ItemDataError("(알 수 없음)", ["문항은 { } 한 덩어리로 적어야 해요."])
    item_id = str(raw.get("id") or "(id 없음)")
    P: list[str] = []

    def need(key, typ=str):
        v = raw.get(key)
        if v is None or (typ is str and not str(v).strip()):
            P.append(f"'{key}' 내용이 비어 있어요.")
            return None
        return v

    title, subject, standard = need("title"), need("subject"), need("standard")
    prompt = need("prompt")
    max_score = raw.get("max_score")
    if not isinstance(max_score, (int, float)) or isinstance(max_score, bool) or max_score <= 0:
        P.append("'max_score'(배점)는 0보다 큰 숫자로 적어 주세요.")
        max_score = 0
    if not str(raw.get("id") or "").strip():
        P.append("'id'가 비어 있어요.")

    materials = []
    for i, m in enumerate(raw.get("materials") or [], 1):
        if not isinstance(m, dict) or not str(m.get("text", "")).strip():
            P.append(f"'materials' {i}번째 제시 자료의 'text'가 비어 있어요.")
            continue
        materials.append((str(m.get("label", "")).strip(), str(m["text"]).strip()))
    if not materials:
        P.append("'materials'(제시 자료)가 한 개도 없어요.")

    conditions = []
    for i, c in enumerate(raw.get("conditions") or [], 1):
        if not isinstance(c, dict) or not isinstance(c.get("no"), int) or not str(c.get("text", "")).strip():
            P.append(f"'conditions' {i}번째 조건은 'no'(정수)와 'text'를 모두 적어야 해요.")
            continue
        conditions.append((c["no"], str(c["text"]).strip()))
    if not conditions:
        P.append("'conditions'(작성 조건)이 한 개도 없어요.")
    cond_nos = {n for n, _ in conditions}

    words: dict[str, list[list[str]]] = {k: [] for k in WORD_KINDS}
    for k, lst in (raw.get("words") or {}).items():
        if k not in WORD_KINDS:
            P.append(f"'words'의 구분 '{k}'은(는) 쓸 수 없어요. {', '.join(WORD_KINDS)} 중에서 고르세요.")
        elif not _is_str_list(lst):
            P.append(f"'words'의 '{k}' 목록은 글자로 된 낱말만 적어야 해요.")
        else:
            words[k] = [[v.strip() for v in w.split("|") if v.strip()] for w in lst]

    elements: list[Element] = []
    seen_codes: set[str] = set()
    for i, e in enumerate(raw.get("elements") or [], 1):
        if not isinstance(e, dict):
            P.append(f"'elements' {i}번째가 올바르지 않아요.")
            continue
        code = str(e.get("code", "")).strip()
        where = f"점검 요소 '{code or i}'"
        if not code:
            P.append(f"'elements' {i}번째에 'code'가 없어요.")
            continue
        if code in seen_codes:
            P.append(f"{where}: 코드가 중복돼요.")
        seen_codes.add(code)
        kind = e.get("kind")
        if kind not in KINDS:
            P.append(f"{where}: 'kind'는 {', '.join(KINDS)} 중 하나여야 해요.")
            continue
        if e.get("condition") not in cond_nos:
            P.append(f"{where}: 'condition' 번호가 작성 조건에 없어요.")
        weight = e.get("weight")
        if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight < 0:
            P.append(f"{where}: 'weight'(배점)는 0 이상의 숫자여야 해요.")
            weight = 0
        groups: list[list[str]] = []
        need_n = 0
        if kind == KIND_CLUES:
            groups = e.get("clues") or []
            if not groups or not all(_is_str_list(g) and g for g in groups):
                P.append(f"{where}: 'clues'는 [[낱말, ...], [낱말, ...]] 모양으로 한 묶음 이상 적어야 해요.")
                groups = []
        elif kind == KIND_WORDS:
            need_n = e.get("need")
            if not isinstance(need_n, int) or need_n < 1:
                P.append(f"{where}: 'need'(필요한 단어 수)는 1 이상의 정수여야 해요.")
                need_n = 1
            if not words[WORD_OK]:
                P.append(f"{where}: 'words'의 '인정' 목록이 비어 있어요.")
        elements.append(Element(code, e.get("condition", 0), str(e.get("name", code)), kind, groups, need_n,
                                str(e.get("question", "")), str(e.get("hint", "")), weight,
                                bool(e.get("ignore_quoted", False))))
    if not elements:
        P.append("'elements'(점검 요소)가 한 개도 없어요.")
    elif max_score and abs(sum(el.weight for el in elements) - max_score) > 1e-9:
        P.append(f"점검 요소 배점의 합({sum(el.weight for el in elements):g})이 'max_score'({max_score:g})와 달라요.")

    misconceptions = []
    for i, m in enumerate(raw.get("misconceptions") or [], 1):
        if not isinstance(m, dict) or not _is_str_list(m.get("words")) or not str(m.get("message", "")).strip():
            P.append(f"'misconceptions' {i}번째는 'words'(낱말 목록)와 'message'가 필요해요.")
            continue
        misconceptions.append((m["words"], m["message"]))

    cues = raw.get("cues") or {}
    negative, overclaim = {}, {}
    if cues.get("negative"):
        n = cues["negative"]
        if not _is_str_list(n.get("words")) or not str(n.get("message", "")).strip():
            P.append("'cues'의 'negative'에는 'words'와 'message'가 필요해요.")
        else:
            bad = [c for c in n.get("apply_to", []) if c not in seen_codes]
            if bad:
                P.append(f"'cues.negative.apply_to'에 없는 요소 코드가 있어요: {', '.join(bad)}")
            negative = n
    if cues.get("overclaim"):
        o = cues["overclaim"]
        if not (_is_str_list(o.get("strong")) and _is_str_list(o.get("outcome")) and str(o.get("message", "")).strip()):
            P.append("'cues'의 'overclaim'에는 'strong', 'outcome', 'message'가 필요해요.")
        else:
            overclaim = o

    model = raw.get("model") or {}
    model_points = {k: str(v) for k, v in (model.get("points") or {}).items()}
    for k in model_points:
        if k not in seen_codes:
            P.append(f"'model.points'에 없는 요소 코드 '{k}'가 있어요.")
    help_ = {}
    for k, steps in (raw.get("help") or {}).items():
        if k not in seen_codes:
            P.append(f"'help'에 없는 요소 코드 '{k}'가 있어요.")
        elif not _is_str_list(steps) or len(steps) != 3:
            P.append(f"'help'의 '{k}'는 3단계 도움말(글 3개)이어야 해요.")
        else:
            help_[k] = steps

    reviews = []
    for i, r in enumerate(raw.get("reviews") or [], 1):
        try:
            opts = r["options"]
            ans = r["answer"]
            if not _is_str_list(opts) or len(opts) < 2 or not isinstance(ans, int) or not 1 <= ans <= len(opts):
                raise ValueError
            if not _is_str_list(r["codes"]) or any(c not in seen_codes for c in r["codes"]):
                raise ValueError
            reviews.append(ReviewCard(r["codes"], r["title"], r["concept"], r.get("example", ""), r["question"],
                                      opts, ans, r.get("explanation", "")))
        except (KeyError, TypeError, ValueError):
            P.append(f"'reviews' {i}번째 복습 카드가 올바르지 않아요. (codes, title, concept, question, options, "
                     "answer(1부터)를 확인하세요)")

    unlock = raw.get("unlock") or {}
    uc, ur = unlock.get("checks", 1), unlock.get("revisions", 1)
    if not (isinstance(uc, int) and isinstance(ur, int) and uc >= 0 and ur >= 0):
        P.append("'unlock'의 'checks', 'revisions'는 0 이상의 정수여야 해요.")
        uc, ur = 1, 1

    if P:
        raise ItemDataError(item_id, P)
    return Item(item_id, title, subject, standard, prompt, max_score, str(raw.get("notice", "")).strip(),
                materials, conditions, words, elements, misconceptions, negative, overclaim,
                str(model.get("full", "")).strip(), model_points, help_, reviews, uc, ur)


def build_items(raw_items) -> tuple[list[Item], list[ItemDataError]]:
    """여러 문항을 읽습니다. 문제가 있는 문항은 건너뛰고 오류를 모아 돌려줍니다."""
    items, errors = [], []
    if not isinstance(raw_items, (list, tuple)):
        return [], [ItemDataError("(전체)", ["ITEMS는 [ ] 목록이어야 해요."])]
    ids = set()
    for raw in raw_items:
        try:
            it = build_item(raw)
            if it.id in ids:
                raise ItemDataError(it.id, ["같은 id의 문항이 두 개 이상 있어요."])
            ids.add(it.id)
            items.append(it)
        except ItemDataError as e:
            errors.append(e)
    return items, errors


# ================================================================== 공통 도구
def norm(text: str) -> str:
    """띄어쓰기를 없애고 소문자로 바꿔 단어 포함 여부를 비교합니다."""
    return re.sub(r"\s+", "", text).lower()


def _hangul_core(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", text)


_PII_PATTERNS = [
    re.compile(r"01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}"),
    re.compile(r"\d{6}\s?-\s?[1-4]\d{6}"),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
]


def detect_pii(text: str) -> bool:
    """전화번호·주민등록번호·이메일 형태가 있으면 True. 이름은 판별하지 않습니다."""
    return any(p.search(text) for p in _PII_PATTERNS)


_QUOTED = re.compile(r"[‘'“\"「『]([^’'”\"」』\n]{1,12})[’'”\"」』]")


def strip_quoted(text: str) -> str:
    """따옴표로 묶은 짧은 말(단어 제시)을 지웁니다."""
    return _QUOTED.sub(" ", text)


def _quoted_tokens(answer: str) -> list[str]:
    out = []
    for m in _QUOTED.finditer(answer):
        tok = re.sub(r"[.,!?\s]", "", m.group(1))
        if tok:
            out.append(tok)
    return out


# ================================================================== 단어 찾기
def find_words(answer: str, entries: list[list[str]]) -> list[str]:
    """답안에 들어 있는 단어(변형 포함)를 찾습니다. 활용형은 어간 포함 여부로 허용합니다."""
    a = norm(answer)
    return [variants[0] for variants in entries if any(norm(v) in a for v in variants)]


def _word_kind_of(token: str, words: dict[str, list[list[str]]]) -> str | None:
    t = norm(token)
    if len(t) < 2:
        return None
    for kind in (WORD_OK, WORD_CHECK, WORD_NO):
        for variants in words[kind]:
            if any(norm(v) in t or t in norm(v) for v in variants):
                return kind
    return None


def check_words(answer: str, el: Element, item: Item) -> tuple[ElementResult, list[str]]:
    """(가)에서 쓰인 설명 단어를 센다. '인정' 단어만 세고, '일반어'는 확인 필요로 돌린다."""
    found = find_words(answer, item.words[WORD_OK])
    generic = find_words(answer, item.words[WORD_GENERIC])
    notes = []
    for tok in dict.fromkeys(_quoted_tokens(answer)):
        kind = _word_kind_of(tok, item.words)
        if kind == WORD_NO:
            notes.append(f"‘{tok}’은(는) 루틴을 설명하는 단어가 아닐 수 있어요. 루틴의 특징을 설명한 말을 다시 찾아보세요.")
        elif kind == WORD_CHECK:
            notes.append(f"‘{tok}’은(는) 글에서 루틴이 아니라고 한 말일 수 있어요. 다시 확인해 보세요.")
    n = len(found)
    common = dict(hint=el.hint, question=el.question)
    if n >= el.need:
        return ElementResult(el.code, el.name, el.condition_no, ST_OK, LEVEL_OK,
                             f"(가)에서 찾은 설명 단어가 {n}개예요.",
                             detail="찾은 단어: " + ", ".join(found), question=el.question), notes
    if n + len(generic) >= el.need:
        return ElementResult(el.code, el.name, el.condition_no, ST_CHECK, LEVEL_CHECK,
                             f"확실히 찾은 설명 단어는 {n}개예요. ‘{generic[0]}’처럼 일반적인 말은 선생님이 함께 확인해요.",
                             detail=("지금까지 찾은 단어: " + ", ".join(found)) if found else "", **common), notes
    return ElementResult(el.code, el.name, el.condition_no, ST_LACK, LEVEL_LACK,
                         f"찾은 설명 단어가 {n}개예요. {el.need}개 이상 찾아 써 보세요.",
                         detail=("지금까지 찾은 단어: " + ", ".join(found)) if found else "", **common), notes


# ================================================================== 내용 단서
def check_clues(answer: str, el: Element) -> ElementResult:
    """낱말 단서만 확인합니다. 의미가 맞는지는 판단하지 않으므로 항상 '확인 필요'입니다."""
    a = norm(strip_quoted(answer) if el.ignore_quoted else answer)
    hit = sum(1 for g in el.clue_groups if any(norm(k) in a for k in g))
    if hit == len(el.clue_groups):
        level, head, hint = LEVEL_OK, "관련된 내용을 쓴 것 같아요. 아래 질문으로 스스로 확인해 보세요.", ""
    elif hit > 0:
        level, head, hint = LEVEL_CHECK, "일부 내용만 보여요. 빠진 부분이 없는지 다시 살펴보세요.", el.hint
    else:
        level, head, hint = LEVEL_LACK, "이 내용이 빠졌을 수 있어요. 지문을 다시 읽고 확인해 보세요.", el.hint
    return ElementResult(el.code, el.name, el.condition_no, ST_CHECK, level, head, hint=hint, question=el.question)


# ================================================================== 문장 형식
_SPLIT = re.compile(r"(?<=[.?!])[\"”’')\]]*\s+|\n+")
_GOOD_END = set("다요까죠네라자군")
_CONNECT_END = set("고며서면나데만")
_NOUN_END = set("기것점등수듯중")
_BANMAL_END = set("어아야해줘워져돼지")   # 반말체는 인정하지 않음


def _ends_with_m(ch: str) -> bool:
    code = ord(ch) - 0xAC00
    return 0 <= code < 11172 and code % 28 == 16


def split_sentences(answer: str) -> list[str]:
    return [s.strip() for s in _SPLIT.split(answer.strip()) if s and s.strip()]


def _classify_sentence(s: str) -> str:
    core = s.rstrip("\"”’')] ")
    body = core.rstrip(".?!… ")
    if not body:
        return "empty"
    last = body[-1]
    if last in _GOOD_END:
        return "ok"
    if _ends_with_m(last) or last in _NOUN_END:
        return "noun"
    if last in _CONNECT_END:
        return "conn"
    if last in _BANMAL_END:
        return "banmal"
    if body.count(",") + body.count("，") >= 2 and len(body) < 30:
        return "list"
    return "ambig"


def check_sentences(answer: str, el: Element) -> ElementResult:
    cls = [(s, _classify_sentence(s)) for s in split_sentences(answer)]
    cls = [(s, c) for s, c in cls if c != "empty"]
    bad = [s for s, c in cls if c in ("noun", "conn", "list", "banmal")]
    ambig = [s for s, c in cls if c == "ambig"]

    def short(s):
        return s if len(s) <= 28 else s[:28] + "…"

    if bad:
        return ElementResult(el.code, el.name, el.condition_no, ST_LACK, LEVEL_LACK,
                             "문장이 끝맺지 않은 곳이 있어요. ‘~다.’, ‘~요.’처럼 끝나는 문장으로 써 보세요.",
                             detail="다시 살펴볼 문장: " + " / ".join(f"“{short(s)}”" for s in bad[:3]),
                             hint=el.hint, question=el.question)
    if ambig:
        return ElementResult(el.code, el.name, el.condition_no, ST_CHECK, LEVEL_CHECK,
                             "문장이 잘 끝맺었는지 프로그램이 확신하기 어려운 곳이 있어요. 소리 내어 읽어 보세요.",
                             detail="확인할 문장: " + " / ".join(f"“{short(s)}”" for s in ambig[:3]),
                             question=el.question)
    if len(cls) < 2:
        return ElementResult(el.code, el.name, el.condition_no, ST_CHECK, LEVEL_CHECK,
                             "문장이 한 개뿐이에요. 조건은 ‘완결된 문장들’로 쓰라고 했어요. 나누어 쓸 수 있는지 살펴보세요.",
                             question=el.question)
    return ElementResult(el.code, el.name, el.condition_no, ST_OK, LEVEL_OK,
                         f"모든 서술이 끝맺은 문장으로 보여요. ({len(cls)}문장)", question=el.question)


# ================================================================== 지문 옮겨 쓰기 · 부정 결론 · 과장
def _ngrams(s: str, n: int = 5) -> set[str]:
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}


def detect_copy(answer: str, materials: list[tuple[str, str]], threshold: float = 0.6) -> list[str]:
    """지문 문장을 거의 그대로 옮긴 답안 문장을 찾습니다(안내용)."""
    grams = _ngrams(_hangul_core(" ".join(t for _, t in materials)))
    hits = []
    for s in split_sentences(answer):
        core = _hangul_core(s)
        if len(core) < 12:
            continue
        g = _ngrams(core)
        if g and len(g & grams) / len(g) >= threshold:
            hits.append(s)
    return hits


_NEG_AFTER = ("이지않", "지않", "이아니", "아니", "않")


def detect_negative(answer: str, words: list[str]) -> bool:
    """따옴표 밖에 부정 표현이 있는지 확인합니다. '부정적이지 않다'처럼 부정하는 말이 이어지면 제외합니다."""
    a = norm(strip_quoted(answer))
    for w in words:
        nw = norm(w)
        for m in re.finditer(re.escape(nw), a):
            tail = a[m.end(): m.end() + 4]
            # '부정적'은 뒤에 어미가 붙으므로 '부정적이지 않다'는 뒤쪽 4글자 안에서 검사
            if not any(tail.startswith(x) for x in _NEG_AFTER):
                return True
    return False


def detect_overclaim(answer: str, strong: list[str], outcome: list[str]) -> bool:
    """한 문장 안에 '반드시/무조건…'과 '이길/승리…'가 함께 있으면 결과를 보장하는 과장일 수 있음."""
    for s in split_sentences(answer):
        n = norm(s)
        if any(norm(x) in n for x in strong) and any(norm(x) in n for x in outcome):
            return True
    return False


# ================================================================== 전체 점검
def run_check(answer: str, item: Item) -> CheckResult:
    """답안 한 개를 점검합니다. 빈 답안은 호출하는 쪽에서 막습니다(여기서는 모두 '없음'으로 처리)."""
    answer = answer or ""
    results: list[ElementResult] = []
    notes: list[str] = []
    for el in item.elements:
        if el.kind == KIND_WORDS:
            r, n = check_words(answer, el, item)
            notes.extend(n)
        elif el.kind == KIND_CLUES:
            r = check_clues(answer, el)
        else:
            r = check_sentences(answer, el)
        results.append(r)

    a = norm(answer)
    for kws, msg in item.misconceptions:
        if any(norm(k) in a for k in kws):
            notes.append(msg)

    # 부정 결론: 해당 요소(관점)의 수준을 '일부'로 낮추고 안내
    neg = item.negative
    if neg and detect_negative(answer, neg["words"]):
        notes.append(neg["message"])
        for i, r in enumerate(results):
            if r.code in neg.get("apply_to", []) and r.level > LEVEL_CHECK:
                results[i] = ElementResult(r.code, r.name, r.condition_no, r.status, LEVEL_CHECK,
                                           "관점이 지문과 반대 방향일 수 있어요. 안내를 읽고 다시 확인해 보세요.",
                                           detail=r.detail, hint=item_hint(item, r.code), question=r.question)
    oc = item.overclaim
    if oc and detect_overclaim(answer, oc["strong"], oc["outcome"]):
        notes.append(oc["message"])

    copied = bool(detect_copy(answer, item.materials))
    if copied:
        notes.append("지문의 문장을 거의 그대로 옮긴 부분이 있어요. 내 말로 바꾸어 써 볼까요?")
        for i, (el, r) in enumerate(zip(item.elements, results)):
            if el.kind == KIND_WORDS and r.status == ST_OK:
                results[i] = ElementResult(r.code, r.name, r.condition_no, ST_CHECK, LEVEL_CHECK,
                                           "지문 문장을 그대로 옮긴 부분이 있어서, 단어를 직접 찾아 쓴 것인지 확인이 필요해요.",
                                           detail=r.detail, hint=el.hint, question=el.question)
    return CheckResult(results, list(dict.fromkeys(notes)), pii=detect_pii(answer), copied=copied)


def item_hint(item: Item, code: str) -> str:
    return next((e.hint for e in item.elements if e.code == code), "")


def is_blank(answer: str | None) -> bool:
    """공백·줄바꿈만 있는 답안도 빈 답안으로 봅니다."""
    return not (answer or "").strip()
