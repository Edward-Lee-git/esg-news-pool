# -*- coding: utf-8 -*-
"""Collect 워크플로의 진입 파일 (2026-12-29 추가, 한국 공휴일 정기 수집 건너뛰기).

외부 스케줄러(cron-job.org)는 월~금 07:30에 정기 수집(advance=true)을 호출하며 공휴일은 구분하지 못한다.
공휴일에 수집이 돌면 그 목록이 제외 기준으로 저장되는데, 사용자가 리포트를 보지 않는 날이라
다음 평일에 그 기사들이 「이미 본 기사」로 제외되어 영구 누락된다(2026-12-25 사례).
그래서 정기(advance) 호출이 공휴일에 오면 수집·저장 없이 끝낸다. 제외 기준(state.json)이 움직이지 않으므로
공휴일 다음 평일에는 collect.py 의 검색 기간(공휴일 앞 평일 00:00부터)이 직전 평일 목록만 제외하고 한꺼번에 수집한다.

- 직접 실행(advance=false)은 공휴일이어도 평소처럼 수집한다.
- 공휴일 판정은 collect.py 의 resolve_window 와 같은 라이브러리(holidays, KR)를 쓴다.
- 판정 중 오류가 나면 건너뛰지 않고 기존처럼 수집한다(건너뛰기 오작동으로 평일 수집이 빠지는 것을 막기 위해).
- 끄려면 환경변수 HOLIDAY_SKIP=off (또는 collect.yml 의 실행 줄을 python scripts/collect.py 로 되돌림).
- collect.py 는 건드리지 않는다(업로드 한계 28KB 근처).
"""
import os
import runpy
import datetime as dt

KST = dt.timezone(dt.timedelta(hours=9))


def advance_run():
    """pool_extras.advance_state() 와 같은 조건(정기 실행)."""
    return (os.environ.get("GITHUB_EVENT_NAME") == "schedule"
            or os.environ.get("ADVANCE_STATE", "").lower() == "true")


def holiday_name(day):
    """day 가 한국 법정공휴일(대체·임시 포함)이면 이름, 아니면 None."""
    import holidays
    kr = holidays.country_holidays("KR", years=[day.year])
    return kr.get(day)


def skip_reason(now=None, advance=None):
    """건너뛸 이유(공휴일 이름)를 돌려준다. 건너뛰지 않으면 None."""
    now = now or dt.datetime.now(KST)
    if advance is None:
        advance = advance_run()
    if not advance:
        return None
    return holiday_name(now.date())


def main():
    if os.environ.get("HOLIDAY_SKIP", "").lower() != "off":
        try:
            name = skip_reason()
        except Exception as e:  # 공휴일 확인 실패 -> 기존처럼 수집
            print(f"[WARN] 공휴일 확인 실패({type(e).__name__}: {e}) -> 건너뛰지 않고 수집합니다")
            name = None
        if name:
            today = dt.datetime.now(KST).strftime("%Y-%m-%d")
            print(f"[SKIP] 오늘({today})은 공휴일({name})이라 정기 수집을 건너뜁니다 "
                  f"(수집 목록·제외 기준을 바꾸지 않음. 다음 평일 수집이 공휴일 앞 평일부터 한꺼번에 모음).")
            return
    here = os.path.dirname(os.path.abspath(__file__))
    runpy.run_path(os.path.join(here, "collect.py"), run_name="__main__")


if __name__ == "__main__":
    main()
