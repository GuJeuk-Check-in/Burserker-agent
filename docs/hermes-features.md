# Discord에서 쓰는 Hermes 기능

`scripts/hermes_features.py`가 서버의 비공개 `config.yaml`을 바꿔요. 기본은 미리보기이고 `--apply`를 붙이면 백업 후 적용해요.
게이트웨이를 다시 시작해야 반영돼요.

    docker exec -i --user hermes -e HOME=/opt/data -e PYTHONPATH=/opt/hermes gujeuk-pm-hermes \
      /opt/hermes/.venv/bin/python - --apply < scripts/hermes_features.py

| 켜는 기능 | 하는 일 |
|---|---|
| web | 공개 웹 검색과 본문 읽기 |
| vision, image_gen | 이미지 이해, 이미지 생성(봇이 쓰는 ChatGPT 계정) |
| delegation | 독립적인 조사를 하위 에이전트에 나눠 맡김(동시 2개, 1단계) |
| todo, clarify | 단계 관리, 버튼으로 되묻기 |
| skills | 스킬 목록과 읽기. 만들기·수정은 소유자 승인 대기로 들어가요. 관리자 목록이 없으면 스크립트가 적용을 거부해요 |
| 음성 메시지 | 서버 안에서 글로 바꿔요. 회의를 전사하는 동안에는 메모리 때문에 1분만 기다리고 포기해요 |
| 사람별 기억 | `remember`/`my_notes`/`forget`. 본인 메시지에 있는 문장만 저장하고 본인 것만 읽어요. 읽은 내용은 그 스레드 대화에 남아요 |

도구가 적어서 `tool_search`는 꺼요. 켜 두면 팀 업무 도구가 검색 뒤로 숨어서 봇이 팀 자료 대신 웹을 먼저 찾을 수 있어요.

## 켜지 않는 기능

- terminal, file, code_execution, browser, computer_use: 같은 컨테이너에 Discord 토큰과 PM 자료가 있어요. 채널의 글이나 웹 문서에 숨은 지시로 새어 나갈 수 있어요.
- session_search: 사람과 채널을 구분하지 않아 PM 비공개 대화가 공개 채널에 나올 수 있어요. 대신 권한을 확인하는 `search`와 `read_discord`를 써요.
- Hermes memory: 모두가 파일 하나를 같이 써요. 대신 사람별 기억을 써요.
- discord, discord_admin: 요청자가 아니라 봇의 권한으로 읽고 써요.
- cronjob: 확인 문구 없이 예약돼요. 대신 `prepare_schedule`을 써요.
