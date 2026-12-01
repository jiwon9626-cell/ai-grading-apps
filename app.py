"""서·논술형 형성평가 웹앱 (Streamlit).

- 점수를 내지 않고, 학생이 조건 충족 여부를 점검하며 답안을 고쳐 쓰도록 돕습니다.
- 학생 답안은 서버에 저장하지 않습니다. 학생이 파일로 내려받아 제출합니다.
- 외부 AI API가 필요 없습니다. 교사용 집계 화면은 주소 뒤에 ?mode=teacher 를 붙여 들어갑니다.
- 문항 내용은 data.py, 점검 로직은 grading.py, 파일·진행 상태는 records.py 에 있습니다.
"""
from __future__ import annotations

import hmac
import io
from pathlib import Path

import streamlit as st

import grading as G
import records as R

BASE = Path(__file__).resolve().parent

STATUS_VIEW = {
    G.ST_OK: (":material/check_circle:", "green"),
    G.ST_CHECK: (":material/search:", "blue"),
    G.ST_LACK: (":material/edit:", "orange"),
}
LEVEL_TEXT = {0: "부족", 1: "일부", 2: "충분"}

st.set_page_config(page_title="서·논술형 형성평가", page_icon=":material/edit_note:", layout="wide")


def load_css() -> None:
    try:
        css = (BASE / "assets" / "style.css").read_text(encoding="utf-8")
        st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
    except OSError:
        pass   # 디자인 파일이 없어도 앱은 동작합니다.


def plain(text: str) -> str:
    """지문을 마크다운 기호로 해석하지 않고 문단만 나누어 보여 줍니다."""
    for ch in ("\\", "*", "_", "#", "$", "~", "`", "<", ">", "[", "]"):
        text = text.replace(ch, "\\" + ch)
    return text.replace("\n", "\n\n")


# ================================================================== 문항 불러오기
def load_items():
    try:
        import data  # noqa: WPS433 (data.py가 깨졌을 때 앱 전체가 멈추지 않게 여기서 불러옵니다)
    except FileNotFoundError:
        return [], [("data.py", ["data.py 파일이 없어요. 저장소에 data.py가 올라가 있는지 확인해 주세요."])]
    except Exception as e:  # 문법 오류 등
        return [], [("data.py", [f"data.py를 읽는 중 오류가 났어요: {type(e).__name__}: {e}",
                                 "따옴표나 쉼표, 괄호가 빠지지 않았는지 확인해 주세요."])]
    items, errs = G.build_items(getattr(data, "ITEMS", None))
    return items, [(e.item_id, e.problems) for e in errs]


# ================================================================== 학습 상태 (문항별로 따로 보관)
def get_state(item: G.Item) -> dict:
    store = st.session_state.setdefault("S", {})
    return store.setdefault(item.id, R.new_state())


def ans_key(item: G.Item) -> str:
    return f"ans::{item.id}"


def do_check(item: G.Item) -> None:
    """[점검하기] 콜백: 현재 답안을 점검하고 결과를 기록합니다(화면을 다시 그리기 전에 실행)."""
    S = get_state(item)
    answer = st.session_state.get(ans_key(item), "")
    S["flash"] = ""
    if G.is_blank(answer):
        S["flash"] = "먼저 답안을 써 보세요."
        return
    try:
        result = G.run_check(answer, item)
    except Exception:  # 점검 로직 오류가 학생 화면을 깨지 않도록
        S["flash"] = "점검하는 중 문제가 생겼어요. 답안은 그대로 있으니 잠시 뒤 다시 눌러 보세요. 계속되면 선생님께 알려 주세요."
        return
    prev = S["last"]["result"].levels() if S.get("last") else None
    S["last"] = {"answer": answer.strip(), "result": result, "prev_levels": prev}
    R.add_check(S, answer, result)


def bump_help(item: G.Item, code: str) -> None:
    S = get_state(item)
    S["help"][code] = min(3, S["help"].get(code, 0) + 1)


# ================================================================== 화면 조각
def stepper(stage: int) -> None:
    cols = st.columns(len(R.STAGES))
    for i, (col, name) in enumerate(zip(cols, R.STAGES), start=1):
        if i < stage:
            cls, icon, tag = "step-done", ":material/check_circle:", "완료"
        elif i == stage:
            cls, icon, tag = "step-now", ":material/radio_button_checked:", "지금"
        else:
            cls, icon, tag = "", ":material/radio_button_unchecked:", "예정"
        with col:
            st.markdown(f"<div class='step-box {cls}'>{i}. {name}</div>", unsafe_allow_html=True)
            st.caption(f"{icon} {tag}")


def status_line(status: str) -> str:
    icon, color = STATUS_VIEW[status]
    return f"{icon} :{color}[**{status}**]"


def element_cards(item: G.Item, S: dict, result: G.CheckResult, interactive: bool) -> None:
    n = R.n_checks(S)
    for e in result.elements:
        with st.container(border=True):
            st.markdown(f"{status_line(e.status)} · **{plain(e.name)}**")
            st.write(e.headline)
            if e.detail:
                st.caption(e.detail)
            if e.hint and e.level < G.LEVEL_OK:
                st.markdown(f":material/lightbulb: {plain(e.hint)}")
            if not interactive:
                continue
            if e.question:
                st.checkbox(f"스스로 확인: {e.question}", key=f"sc::{item.id}::{n}::{e.code}")
            steps = item.help.get(e.code)
            if steps:
                used = S["help"].get(e.code, 0)
                with st.expander(f"생각 도움말 ({used}/3단계 확인함)", expanded=used > 0):
                    for i in range(used):
                        st.markdown(f"**{i + 1}단계** · {plain(steps[i])}")
                    if used < 3:
                        st.button(f"{used + 1}단계 도움말 보기", key=f"help::{item.id}::{e.code}::{used}",
                                  on_click=bump_help, args=(item, e.code))
                    else:
                        st.caption("도움말을 모두 확인했어요. 내 글에 반영해 다시 점검해 보세요.")


def results_section(item: G.Item, S: dict, answer: str) -> None:
    last = S.get("last")
    if not last:
        return
    result: G.CheckResult = last["result"]
    st.divider()
    st.subheader("점검 결과")
    st.caption(G.LIMITATION_NOTE)
    if R.is_stale(S, answer):
        # 답안을 고친 뒤에는 이전 결과를 현재 답안의 결과처럼 보여 주지 않습니다.
        st.warning("점검한 뒤에 답안을 고쳤어요. 아래 결과는 고치기 전 답안 기준이에요. 다시 [점검하기]를 눌러 보세요.")
        with st.expander("고치기 전 답안의 점검 결과 보기", expanded=False):
            element_cards(item, S, result, interactive=False)
        return
    c = result.counts()
    st.markdown(f"**충족 {c[G.ST_OK]}개 · 확인 필요 {c[G.ST_CHECK]}개 · 아직 부족 {c[G.ST_LACK]}개**")
    better = R.improved_codes(last.get("prev_levels"), result.levels())
    if better:
        names = {e.code: e.name for e in result.elements}
        st.success("지난 점검보다 좋아진 부분: " + ", ".join(names[b] for b in better))
    element_cards(item, S, result, interactive=True)
    for note in result.notes:
        st.markdown(f":material/chat: {plain(note)}")


def compare_section(item: G.Item, S: dict) -> None:
    if R.n_checks(S) == 0 or not item.model_full:
        return
    st.divider()
    st.subheader("모범 답안과 견주어 보기")
    if not R.is_unlocked(S, item):
        st.info(f"모범 답안은 점검을 {item.unlock_checks}번 이상, 답안을 고쳐 쓴 뒤 다시 점검하기를 {item.unlock_revisions}번 이상 한 다음에 볼 수 있어요. "
                f"(지금: 점검 {R.n_checks(S)}회, 고쳐 쓴 횟수 {R.n_revisions(S)}회) 답안을 한 번 고쳐 쓰고 다시 점검해 보세요.")
        return
    st.caption("모범 답안은 하나의 예시예요. 표현이 달라도 뜻이 같으면 괜찮아요. 내 답안과 요소별로 견주어 직접 골라 보세요.")
    with st.container(border=True):
        st.markdown("**모범 답안 (예시)**")
        st.markdown(plain(item.model_full))
    for e in item.elements:
        point = item.model_points.get(e.code)
        if not point:
            continue
        with st.container(border=True):
            st.markdown(f"**{plain(e.name)}**")
            st.markdown(plain(point))
            choice = st.radio("내 답안은?", ["같은 뜻이에요", "조금 달라요", "빠졌어요"], index=None, horizontal=True,
                              key=f"cmp::{item.id}::{e.code}")
            S["compare"][e.code] = choice or ""


def reflect_section(item: G.Item, S: dict) -> None:
    if not R.is_unlocked(S, item):
        return
    st.divider()
    st.subheader("돌아보기")
    r = S["reflect"]
    r["q1"] = st.text_area("1. 처음 답안보다 좋아진 점은 무엇인가요?", key=f"q1::{item.id}", height=90, max_chars=500)
    r["q2"] = st.multiselect("2. 아직 어려운 부분은 어디인가요?", [e.name for e in item.elements], key=f"q2::{item.id}")
    r["q3"] = st.text_area("3. 다음에 글을 쓸 때 해 볼 것은 무엇인가요?", key=f"q3::{item.id}", height=90, max_chars=500)


def review_section(item: G.Item, S: dict) -> None:
    if not S["checks"]:
        return
    cards = R.review_cards_for(item, R.weak_codes(S))
    if not cards:
        return
    st.divider()
    st.subheader("복습 카드")
    st.caption("가장 최근 점검에서 더 살펴볼 부분의 카드만 보여요.")
    for i, card in enumerate(cards):
        with st.expander(card.title, expanded=False):
            st.markdown(plain(card.concept))
            if card.example:
                st.caption("예시: " + card.example)
            pick = st.radio(card.question, card.options, index=None, key=f"rv::{item.id}::{i}")
            if pick is not None:
                ok = card.options.index(pick) + 1 == card.answer
                S["review"][card.title] = ok
                (st.success if ok else st.warning)(("맞아요. " if ok else "다시 생각해 볼까요? ") + card.explanation)


def download_section(item: G.Item, S: dict, answer: str) -> None:
    st.divider()
    st.subheader("내 답안 파일로 저장하기")
    st.caption("답안은 이 사이트에 저장되지 않아요. 파일을 내려받아 선생님이 알려 준 방법으로 제출하세요.")
    number = st.text_input("제출 번호 (선택)", key=f"num::{item.id}", max_chars=12,
                           help="이름 대신 선생님이 알려 준 번호만 쓰세요.")
    ok_number = R.number_is_valid(number)
    if not ok_number:
        st.warning("제출 번호에는 숫자, 영문, 하이픈(-)만 쓸 수 있어요. 이름은 쓰지 마세요.")
    pii = G.detect_pii(answer)
    if pii:
        st.warning("전화번호나 이메일처럼 보이는 내용이 있어요. 개인정보를 지운 뒤에 저장할 수 있어요.")
    if R.is_stale(S, answer):
        st.info("마지막 점검 뒤에 답안을 고쳤어요. 다시 점검하면 파일에 최신 점검 결과가 담겨요. 지금 저장해도 되지만, 점검 결과는 고치기 전 답안 기준으로 적혀요.")
    blank = G.is_blank(answer)
    data, err = None, False
    if not blank and ok_number and not pii:
        try:
            n = R.n_checks(S)
            selfcheck = {e.code: bool(st.session_state.get(f"sc::{item.id}::{n}::{e.code}"))
                         for e in item.elements}
            result = S["last"]["result"] if S.get("last") else None
            data = R.build_submission(item, answer, number, S, result, selfcheck)
        except Exception:
            err = True
            st.error("파일을 만들지 못했어요. 답안을 복사해 두고, 화면을 새로고침한 뒤 다시 시도해 주세요.")
    if blank:
        st.caption("답안을 쓰면 저장할 수 있어요.")
    st.download_button("내 답안 파일로 저장하기", data=data if data is not None else b"",
                       file_name=R.safe_filename(item, number if ok_number else ""), mime="text/plain",
                       disabled=data is None or err, key=f"dl::{item.id}", width="stretch")


def record_tab(item: G.Item, S: dict) -> None:
    st.subheader("학습 기록")
    st.caption("기록 파일에는 점검 결과만 들어 있고 답안 글은 들어 있지 않아요. 이 사이트에는 저장되지 않으니 필요하면 내려받아 보관하세요.")
    codes = [e.code for e in item.elements]

    def row(label, final_levels):
        return {"회차": label, **{c: LEVEL_TEXT.get(final_levels.get(c), "-") for c in codes}}

    up = st.file_uploader("이전 학습 기록 불러오기 (선택)", type=["json"], key=f"recup::{item.id}")
    if up is not None:
        try:
            S["prior"] = R.parse_record(up.getvalue(), item)
            st.success(f"이전 기록 {len(S['prior'])}회를 불러왔어요.")
        except ValueError as e:
            st.error(str(e))

    rows = []
    for i, s in enumerate(S["prior"], start=1):
        rows.append(row(f"이전 {i}회차 ({s.get('saved', '')})",
                        {c: v.get("level") for c, v in s["final"].items()}))
    for i, ck in enumerate(S["checks"], start=1):
        rows.append(row(f"오늘 점검 {i}", ck["levels"]))
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
        st.caption("요소별 수준이에요. ‘충분’은 점검에서 걸리는 것이 없다는 뜻이고, 점수가 아니에요. 의미 확인이 필요한 요소는 ‘충분’이어도 선생님이 확인해요.")
        st.caption("요소: " + " · ".join(f"{e.code} {e.name}" for e in item.elements))
    else:
        st.info("아직 점검한 기록이 없어요. [문항 풀이]에서 답안을 쓰고 점검해 보세요.")
    c1, c2, c3 = st.columns(3)
    c1.metric("오늘 점검", f"{R.n_checks(S)}회")
    c2.metric("고쳐 쓴 횟수", f"{R.n_revisions(S)}회")
    c3.metric("도움말 확인", f"{sum(S['help'].values())}회")
    try:
        result = S["last"]["result"] if S.get("last") else None
        rec = R.build_record(item, S, result)
        st.download_button("학습 기록 파일 저장하기", data=rec, file_name=R.record_filename(item),
                           mime="application/json", disabled=not S["checks"] and not S["prior"],
                           key=f"recdl::{item.id}")
    except Exception:
        st.error("학습 기록 파일을 만들지 못했어요. 화면을 새로고침한 뒤 다시 시도해 주세요.")


# ================================================================== 학생 화면
def student_view(items: list[G.Item]) -> None:
    item = items[0]
    if len(items) > 1:
        pick = st.selectbox("문항 선택", range(len(items)), format_func=lambda i: items[i].title)
        item = items[pick]
    S = get_state(item)
    answer = st.session_state.get(ans_key(item), "")
    unlocked = R.is_unlocked(S, item)
    stage = R.current_stage(S, answer, unlocked)

    st.title(item.title)
    st.caption(item.subject)
    if item.notice:
        st.info(item.notice)
    stepper(stage)
    st.progress(stage / len(R.STAGES), text=f"학습 진행: {stage}/{len(R.STAGES)}단계 ({R.STAGES[stage - 1]})")

    tab_work, tab_rec = st.tabs(["문항 풀이", "학습 기록"])
    with tab_work:
        left, right = st.columns(2, gap="large")
        with left:
            st.subheader("제시 자료")
            with st.container(height=620, border=True):
                for label, text in item.materials:
                    if label:
                        st.markdown(f"**{plain(label)}**")
                    st.markdown(plain(text))
        with right:
            st.subheader("문항")
            st.markdown(f"**{plain(item.prompt)}**")
            st.markdown("**<조건>**".replace("<", "\\<").replace(">", "\\>"))
            for no, cond in item.conditions:
                st.markdown(f"{no}. {plain(cond)}")
            answer = st.text_area("내 답안", key=ans_key(item), height=300, max_chars=10000,
                                  placeholder="여기에 답안을 쓰세요.")
            st.caption(f"{len(answer.strip())}자 (공백 포함)")
            if G.detect_pii(answer):
                st.warning("전화번호나 이메일처럼 보이는 내용이 있어요. 개인정보는 지워 주세요.")
            st.button("점검하기", key=f"chk::{item.id}", type="primary", width="stretch",
                      on_click=do_check, args=(item,))
            if S.get("flash"):
                st.warning(S["flash"])
        results_section(item, S, answer)
        compare_section(item, S)
        reflect_section(item, S)
        review_section(item, S)
        download_section(item, S, answer)
    with tab_rec:
        record_tab(item, S)


# ================================================================== 교사용 집계 화면
def teacher_password() -> str | None:
    try:
        pw = st.secrets.get("teacher_password")
    except Exception:  # secrets 파일이 없는 경우
        return None
    return str(pw) if pw else None


def teacher_view(items: list[G.Item]) -> None:
    st.title("교사용 집계")
    pw = teacher_password()
    if pw is None:
        st.error("교사용 비밀번호가 설정되지 않아서 이 화면을 열 수 없어요. "
                 "Streamlit Community Cloud의 Settings > Secrets에 teacher_password를 등록한 뒤 다시 열어 주세요. (README 참고)")
        return
    if not st.session_state.get("teacher_ok"):
        typed = st.text_input("비밀번호", type="password")
        if st.button("들어가기"):
            if hmac.compare_digest(typed.encode("utf-8"), pw.encode("utf-8")):
                st.session_state["teacher_ok"] = True
                st.rerun()
            else:
                st.error("비밀번호가 맞지 않아요.")
        return
    item = items[0]
    if len(items) > 1:
        item = items[st.selectbox("문항", range(len(items)), format_func=lambda i: items[i].title)]
    st.caption("학생이 낸 제출 파일(.txt)을 한꺼번에 올리세요. 파일은 이 화면에서만 읽고 서버에 저장하지 않아요. "
               "아래 결과는 낱말·문장 모양 기준의 참고 정보이며, 의미 평가는 선생님이 답안을 읽고 해요.")
    ups = st.file_uploader("제출 파일 올리기", type=["txt"], accept_multiple_files=True, key="tup")
    if not ups:
        return
    subs, errs, warns = R.load_files([(u.name, u.getvalue()) for u in ups], item)
    for e in errs:
        st.error(e)
    for w in warns:
        st.warning(w)
    if not subs:
        return
    agg = R.aggregate(subs, item)
    c = st.columns(4)
    c[0].metric("읽은 제출", f"{agg['n']}명")
    c[1].metric("평균 점검", f"{agg['avg_checks']}회")
    c[2].metric("평균 고쳐 쓴 횟수", f"{agg['avg_revisions']}회")
    c[3].metric("도움말 사용", f"{agg['help_users']}명")
    st.subheader("요소별 현황")
    st.dataframe([{"요소": f"{code} {v['name']}", **v["statuses"], "더 살펴볼 학생": v["lacking"]}
                  for code, v in agg["per_element"].items()], hide_index=True, width="stretch")
    st.subheader("학생별 표")
    rows = R.student_rows(subs, item)
    st.dataframe(rows, hide_index=True, width="stretch")
    import csv
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    st.download_button("학생별 표 내려받기 (CSV)", buf.getvalue().encode("utf-8-sig"), "집계.csv", "text/csv")
    st.subheader("먼저 읽어 볼 답안")
    for r in R.needs_review(subs, item):
        with st.expander(f"제출 번호 {r['number']} · " + ", ".join(r["reasons"])):
            st.write(r["answer"])


# ================================================================== 시작
load_css()
ITEMS, PROBLEMS = load_items()
if PROBLEMS:
    st.error("문항 데이터에 고칠 곳이 있어요. (선생님께 알려 주세요)")
    for name, probs in PROBLEMS:
        with st.expander(f"문항: {name}", expanded=True):
            for p in probs:
                st.markdown(f"- {p}")
if not ITEMS:
    st.stop()
if st.query_params.get("mode") == "teacher":
    teacher_view(ITEMS)
else:
    student_view(ITEMS)
