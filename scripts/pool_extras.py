# -*- coding: utf-8 -*-
"""
collect.py 보조 모듈 (scripts/pool_extras.py) - collect.py 와 같은 폴더에 있어야 한다.

  - 검색어 검증·리스크 신호어
  - 중복 판정용 주소 정규화(url_key)
  - 전문지 사이트 자체 RSS 수집
  - 직전 정기 수집본과 겹치는 기사 제외(state.json)
"""

import os
import re
import json
import html
import zlib
import urllib.parse
import urllib.robotparser
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import requests
import feedparser

KST = ZoneInfo("Asia/Seoul")


def norm(t):
    return re.sub(r"[^0-9a-z가-힣]", "", (t or "").lower())


# ---------------------------------------------------------------
# 검색어 검증 및 리스크 신호
# ---------------------------------------------------------------
def verify(query, text):
    """검색어의 모든 낱말이 대상 텍스트(제목+요약)에 실제로 있는지 확인한다.
    네이버 검색이 형태소 분해로 돌려준 무관한 기사를 걸러내는 용도."""
    t = (text or "").lower().replace(" ", "")
    for w in re.split(r"\s+", (query or "").strip().strip('"')):
        w = w.strip('"').lower().replace(" ", "")
        if not w or w in ("or", "and"):
            continue
        if w not in t:
            return False
    return True


# 제목에 이 표현이 있으면 부정이슈 가능성이 있는 기사로 본다.
# 검색어가 본문 깊숙이만 언급된 기사(요약문에 안 잡히는 경우)를 살려두기 위한 장치.
RISK_WORDS = [
    "제재", "처분", "과징금", "벌금", "시정명령", "불승인", "불허", "반려",
    "적발", "고발", "기소", "수사", "조사", "압수", "감사", "지적", "논란",
    "의혹", "혐의", "담합", "배임", "횡령", "탈세", "소송", "피소", "패소",
    "사고", "사망", "부상", "붕괴", "화재", "누출", "재해", "리콜", "결함",
    "하자", "불량", "파업", "쟁의", "해고", "갑질", "괴롭힘", "성희롱",
    "차별", "오염", "그린워싱", "인권", "아동노동", "강제노동",
    "유상증자", "지분희석", "주주가치", "소액주주", "반발", "항의", "시위",
    "국정감사", "청문회", "제동", "중단", "취소", "박탈", "경고",
    "scandal", "controversy", "lawsuit", "fine", "penalty", "probe",
    "investigation", "violation", "dispute", "protest", "accident",
    "sengketa", "konflik", "tuntut", "protes", "deforestasi",
    "amenda", "accident", "greva",
]


# 리스크 신호가 있어도 부정이슈가 아닌 정형 기사 유형.
# 증시 시황("코스피 붕괴"), 부고, 인사 등은 신호어가 들어가도 제외한다.
BOILERPLATE = [
    "코스피", "코스닥", "증시", "시황", "마감", "장중", "개장", "환율",
    "부고", "부음", "별세", "모친상", "부친상", "빙부상", "빙모상", "궂긴",
    "인사]", "[인사", "승진", "취업박람회", "job festival", "채용박람회",
    "주간증시", "특징주", "상한가", "하한가", "공모주",
]


def has_risk_signal(title):
    t = (title or "").lower()
    if any(b.lower() in t for b in BOILERPLATE):
        return False
    return any(w.lower() in t for w in RISK_WORDS)


# 추적용 파라미터는 같은 기사 판정에서 무시한다. 그 외 쿼리스트링(기사번호 등)은 보존한다.
# 예: articleView.html?idxno=1234 의 idxno 가 잘리면 그 사이트의 모든 기사가 같은 주소가 된다.
_TRACK_PARAMS = {"oc", "ved", "ei", "fbclid", "gclid", "ref", "from", "mkt_tok"}


def url_key(u):
    try:
        sp = urllib.parse.urlsplit(u or "")
        q = sorted((k, v) for k, v in urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in _TRACK_PARAMS)
        host = sp.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host + sp.path + ("?" + urllib.parse.urlencode(q) if q else "")
    except Exception:
        return u or ""


# ---------------------------------------------------------------
# 전문지 사이트 자체 RSS
# ---------------------------------------------------------------
# 구글 뉴스 RSS로 받은 기사는 원문 주소가 없어(google:매체명) 리포트에서
# "원문 링크 미확인"이 된다. 전문지는 사이트 자체 RSS를 쓰면 원문 주소가
# 그대로 들어오고 구글의 100건 상한도 없다. 열리지 않는 곳은 기존 구글 훑기를 쓴다.
# 직접 수집(RSS) 대상이자 목록 절단 우선순위 0등급인 전문지. 대한경제(dnews.co.kr)는 RSS가 없고(2026-10 확인) 2026-10-26 사용자 결정으로
# 전문지에서 빼고 일반 매체와 똑같이 취급한다(훑기·검색어 결과로만 들어오고 우선순위 혜택 없음).
DIRECT_FEED_DOMAINS = ["impacton.net", "esgeconomy.com", "labortoday.co.kr"]
DIRECT_FEED_PATHS = ["/rss/allArticle.xml", "/rss/rss.xml", "/rss.xml", "/feed/", "/rss/"]
DIRECT_UA = {"User-Agent": "Mozilla/5.0 (compatible; news-pool/1.0)"}
# 주소를 직접 지정해 읽는 피드(홈페이지에서 자동으로 못 찾는 주소). 등급은 EXTRA_FEED_PRIORITY 로 매체마다 정한다.
#   1 = 요약에만 낱말이 있는 확정 기사와 같은 등급(상한 절단에서 훑기·약한 태그보다 늦게 잘림) / 3 = 훑기와 같음(사실상 목록에 안 남음)
#   검색어(네이버)로 걸린 같은 매체 기사는 자기 등급이 더 좋으면 그대로 둔다(등급을 낮추지 않는다).
# 읽기 전에 그 사이트의 robots.txt 를 확인해 자동 접속을 허용하지 않으면(우리 UA 기준) 읽지 않는다. 열리지 않으면 구글 훑기를 쓴다.
# 더구루: 2026-11-23 RSS 주소와 robots.txt(일반 접속 허용, Python-urllib 만 불허) 확인, 사용자 결정으로 1등급.
EXTRA_FEEDS = {"theguru.co.kr": "https://www.theguru.co.kr/data/rss/news.xml"}
EXTRA_FEED_PRIORITY = {"theguru.co.kr": 1}
# 날짜 문자열 끝에 시간대 표기(+0900, GMT, Z, KST 등)가 있는지 본다.
_TZ_RE = re.compile(r"(?:[+-]\d{2}:?\d{2}|Z|GMT|UTC|UT|[ECMP][SD]T|KST)\s*$")
# 홈페이지에서 RSS 주소를 찾는 데 쓰는 패턴
_ALT_RE = re.compile(r'<link\b[^>]*type=["\']application/(?:rss|atom)\+xml["\'][^>]*>', re.I)
_HREF_RE = re.compile(r'href=["\']([^"\']+)["\']', re.I)
_ANY_RSS_RE = re.compile(r'href=["\']([^"\']*(?:rss|feed)[^"\']*)["\']', re.I)
_SKIP_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".css", ".js")


def _parse_feed(content, domain):
    """RSS 본문을 기사 목록으로 바꾼다. RSS가 아니거나 기사가 3건 미만이면 None."""
    feed = feedparser.parse(content)
    ents = [e for e in feed.entries if (e.get("link") or "").startswith("http")]
    if len(ents) < 3:
        return None
    items = []
    for e in ents:
        pub, naive = None, False
        pp = e.get("published_parsed") or e.get("updated_parsed")
        if pp:
            raw = (e.get("published") or e.get("updated") or "").strip()
            if _TZ_RE.search(raw):
                t = dt.datetime(*pp[:6], tzinfo=dt.timezone.utc).astimezone(KST)
            else:
                # 시간대 표기가 없는 날짜는 사이트가 쓴 한국 시각 그대로로 본다.
                t = dt.datetime(*pp[:6], tzinfo=KST)
                naive = True
            pub = t.isoformat()
        items.append({
            "title": html.unescape(re.sub(r"<[^>]+>", "", e.get("title", "") or "")).strip(),
            "media": domain,
            "published": pub,
            "url": e["link"],
            "tags": {"sw"},
            "confirmed": True,
            "risk": False,
            "naive_tz": naive,
        })
    return items


def _try_feed(url, domain):
    """주소 하나를 시도한다. (기사목록, None) 또는 (None, 사유)."""
    try:
        r = requests.get(url, headers=DIRECT_UA, timeout=6)
    except requests.exceptions.SSLError:
        return None, "접속 오류(SSLError)"
    except Exception as e:
        return None, f"접속 오류({type(e).__name__})"
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    items = _parse_feed(r.content, domain)
    if items is None:
        return None, "RSS 형식이 아니거나 기사 3건 미만"
    return items, None


def _robots_ok(url):
    """그 주소를 우리 수집기(UA news-pool)가 읽어도 되는지 robots.txt 로 확인한다. robots.txt 가 없거나 읽지 못하면 허용으로 본다."""
    try:
        p = urllib.parse.urlsplit(url)
        r = requests.get(f"{p.scheme}://{p.netloc}/robots.txt", headers=DIRECT_UA, timeout=6)
        if r.status_code != 200:
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(r.text.splitlines())
        return rp.can_fetch("news-pool", url)
    except Exception:  # noqa
        return True


def _extra_one(domain, url):
    """주소를 직접 지정한 피드 하나. 성공하면 (기사목록, 주소), 실패하면 ([], 사유)."""
    if not _robots_ok(url):
        return [], "robots.txt 가 자동 접속을 허용하지 않음"
    items, why = _try_feed(url, domain)
    return (items, url) if items else ([], why)


def _discover(base, domain):
    """홈페이지에서 RSS 주소 후보를 찾는다(같은 사이트 주소만 인정).
    1순위: <link rel="alternate" type="application/rss+xml"> 선언, 2순위: href에 rss/feed가 들어간 링크."""
    try:
        r = requests.get(base + "/", headers=DIRECT_UA, timeout=6)
        if r.status_code != 200:
            return []
        page = r.content.decode("utf-8", errors="ignore")
    except Exception:
        return []
    cands = []
    for tag in _ALT_RE.findall(page):
        m = _HREF_RE.search(tag)
        if m:
            cands.append(m.group(1))
    cands += _ANY_RSS_RE.findall(page)
    out = []
    for h in cands:
        u = urllib.parse.urljoin(base + "/", html.unescape(h.strip()))
        host = urllib.parse.urlparse(u).netloc.lower()
        if not u.startswith("http") or u.lower().split("?")[0].endswith(_SKIP_EXT):
            continue
        if not (host == domain or host.endswith("." + domain)):
            continue                      # 다른 사이트로 가는 주소는 따라가지 않는다
        if u not in out:
            out.append(u)
    return out[:8]


def _direct_one(domain):
    """한 매체의 자체 RSS를 찾는다. 성공하면 (기사목록, 사용한 주소), 실패하면 ([], 사유).
    1) 흔한 경로를 순서대로 시도, https 인증서 오류(SSLError)가 난 사이트만 http를 한 번 더 시도
    2) 서버는 응답하는데 경로가 틀렸으면 홈페이지에서 RSS 주소를 찾아 시도
    공개 헤드라인을 읽을 뿐 로그인·키를 보내지 않으며, 어떤 주소를 썼는지는 로그에 남는다."""
    last = "후보 주소 모두 실패"
    bases = [f"https://www.{domain}", f"https://{domain}"]
    ssl_failed, extended, i, alive = False, False, 0, []
    while i < len(bases):
        base = bases[i]
        i += 1
        for path in DIRECT_FEED_PATHS:
            items, why = _try_feed(base + path, domain)
            if items:
                return items, base + path
            last = why
            if why == "접속 오류(SSLError)":
                ssl_failed = True
                break                      # 같은 주소의 다른 경로도 같은 오류이므로 건너뛴다
            if not why.startswith("접속 오류") and base not in alive:
                alive.append(base)         # 서버는 응답함(404, RSS 아닌 페이지 등)
        if i == len(bases) and ssl_failed and not extended:
            extended = True
            bases += [f"http://www.{domain}", f"http://{domain}"]
    for base in alive[:2]:
        for url in _discover(base, domain):
            items, why = _try_feed(url, domain)
            if items:
                return items, url + " (홈페이지에서 자동 발견)"
            last = why
    return [], last


def fetch_direct_feeds(domains, end):
    """전문지 자체 RSS를 병렬로 가져온다. 결과는 로그에 매체별로 남긴다."""
    if not domains:
        return []
    with ThreadPoolExecutor(max_workers=len(domains)) as ex:
        results = list(ex.map(_direct_one, domains))
    out = []
    for d, (items, info) in zip(domains, results):
        if not items:
            print(f"  direct {d}: 사용 불가 ({info}) -> 구글 훑기로 대체")
            continue
        dated, naive, oldest = 0, 0, None
        for a in items:
            if a.pop("naive_tz", False):
                naive += 1
            if not a["published"]:
                continue
            dated += 1
            t = dt.datetime.fromisoformat(a["published"])
            if oldest is None or t < oldest:
                oldest = t
        old_txt = f"{oldest:%m-%d %H:%M}" if oldest else "날짜없음"
        note = " [http 사용: https 인증서 오류]" if info.startswith("http://") else ""
        print(f"  direct {d}: +{len(items)}건 (날짜 {dated}건, 가장 오래된 {old_txt}, "
              f"시간대표기없음 {naive}건은 한국시각으로 해석) <- {info}{note}")
        out += items
    out += _fetch_extra_feeds()
    return out


def _fetch_extra_feeds():
    """주소를 직접 지정한 피드(EXTRA_FEEDS)를 읽는다. 어떤 오류도 수집을 멈추지 않는다. 결과는 로그에 매체별로 남긴다."""
    out = []
    for d, url in EXTRA_FEEDS.items():
        try:
            items, info = _extra_one(d, url)
        except Exception as e:  # noqa
            items, info = [], f"오류({type(e).__name__})"
        if not items:
            print(f"  feed {d}: 사용 불가 ({info}) -> 구글 훑기로 대체")
            continue
        dated, naive, oldest = 0, 0, None
        for a in items:
            if a.pop("naive_tz", False):
                naive += 1
            if not a["published"]:
                continue
            dated += 1
            t = dt.datetime.fromisoformat(a["published"])
            if oldest is None or t < oldest:
                oldest = t
        old_txt = f"{oldest:%m-%d %H:%M}" if oldest else "날짜없음"
        print(f"  feed {d}: +{len(items)}건 (날짜 {dated}건, 가장 오래된 {old_txt}, 시간대표기없음 {naive}건은 한국시각으로 해석) "
              f"<- {info} (우선순위 {EXTRA_FEED_PRIORITY.get(d, 3)}등급)")
        out += items
    return out


# ---------------------------------------------------------------
# 직전 수집본과 겹치는 기사 제외
# ---------------------------------------------------------------
# 수집 기간이 "직전 영업일 00:00 ~ 지금"이라 날마다 앞 시간대가 겹친다. 정상일에는 4~9%이지만
# 휴일에 수집이 돈 뒤의 월요일이나 늦게 돈 실행 다음 날에는 30%를 넘는다.
# 기간을 줄이면 직전 수집 이후에 뒤늦게 색인된 기사를 놓치므로 기간은 그대로 두고,
# "직전 날짜의 정기 수집본에 이미 실린 기사"만 뺀다. 세트별로 따로 관리한다.
# 수동 실행은 기준을 바꾸지 않는다. 시험 삼아 돌린 결과가 다음 날 제외 기준을 오염시키면
# 루틴이 읽지 않은 기사가 빠져 누락이 생기기 때문이다. (중복은 허용해도 누락은 안 된다)
STATE_FILE = "state.json"
STATE_SETS = ("a", "b", "c")


def _h(text):
    # 비교용 짧은 키. 암호학적 강도는 필요 없고, 두 체크섬을 이어 붙여 충돌 확률을 무시할 수 있게 한다.
    b = (text or "").encode("utf-8")
    return f"{zlib.crc32(b):08x}{zlib.adler32(b):08x}"


def article_keys(a):
    ks = {_h(norm(a.get("title", "")))}
    u = a.get("url") or ""
    if u.startswith("http") and "news.google.com" not in u:
        ks.add(_h(url_key(u)))
    return ks


def _state_path(root):
    return os.path.join(root, "pool", STATE_FILE)


def load_state(root):
    try:
        with open(_state_path(root), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and "date" in d else None
    except Exception:
        return None


def pool_collected_date(root):
    try:
        with open(os.path.join(root, "pool", "index.txt"), encoding="utf-8") as f:
            m = re.match(r"collected:\s*(\d{4}-\d{2}-\d{2})", f.readline())
            return m.group(1) if m else None
    except Exception:
        return None


def keys_from_pool_files(root):
    """state.json 이 아직 없을 때의 초기값. 저장소에 남아 있는 직전 수집본에서 키를 만든다."""
    out = {k: set() for k in STATE_SETS}
    for k in STATE_SETS:
        for i in range(1, 12):
            path = os.path.join(root, "pool", f"set-{k}-{i}.txt")
            if not os.path.exists(path):
                break
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("#") or not line.strip():
                        continue
                    parts = line.rstrip("\n").split(" | ")
                    if len(parts) >= 4:
                        out[k] |= article_keys({"title": parts[2], "url": parts[3]})
    return out


def exclusion_sets(root, state, today):
    """오늘 실행이 제외 기준으로 삼을 키 집합과 출처 설명을 돌려준다."""
    if state:
        if state["date"] >= today:      # 오늘 이미 정기 수집이 있었다 -> 그 이전 날짜 기준을 계속 쓴다
            keys = state.get("prev_keys") or {}
            return {k: set(keys.get(k, [])) for k in STATE_SETS}, "직전 날짜 정기 수집본"
        # 2026-12-28 추가: 평일 공휴일 다음 날은 검색 기간이 공휴일 앞 평일까지 늘어난다(resolve_window). 직전 수집본(keys)은
        # 그 앞 평일 기사를 이미 제외하고 만들어져 그 기사가 다시 들어오므로, 그 전 수집본(prev_keys)도 함께 제외한다.
        keys, prev = state.get("keys") or {}, state.get("prev_keys") or {}
        src = f"{state['date']} 정기 수집본" + ("+그 전 수집본" if any(prev.get(k) for k in STATE_SETS) else "")
        return {k: set(keys.get(k, [])) | set(prev.get(k, [])) for k in STATE_SETS}, src
    d = pool_collected_date(root)           # 첫 실행: 저장소에 남은 수집본이 오늘 것이 아니면 그것을 기준으로
    if d and d < today:
        return keys_from_pool_files(root), f"{d} 수집본(초기값)"
    return {k: set() for k in STATE_SETS}, "없음(첫 실행)"


def advance_state():
    """정기(schedule) 실행이거나 ADVANCE_STATE=true 일 때만 다음 날의 제외 기준을 갱신한다."""
    return (os.environ.get("GITHUB_EVENT_NAME") == "schedule"
            or os.environ.get("ADVANCE_STATE", "").lower() == "true")


def save_state(root, today, kept, base):
    # base 는 exclusion_sets 의 합집합(직전+그 전 수집본)일 수 있다. prev_keys 에는 직전 정기 수집본 하나만 저장해
    # 날마다 불어나지 않게 한다(기존 값과 같은 의미: 이 실행이 직전 수집본으로 삼은 키).
    prev = base
    try:
        with open(_state_path(root), encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and str(old.get("date", "")) < today and isinstance(old.get("keys"), dict):
            prev = {k: set(old["keys"].get(k, [])) for k in STATE_SETS}
    except Exception:
        pass
    d = {"date": today,
         "keys": {k: sorted(kept.get(k, set())) for k in STATE_SETS},
         "prev_keys": {k: sorted(prev.get(k, set())) for k in STATE_SETS}}
    with open(_state_path(root), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
