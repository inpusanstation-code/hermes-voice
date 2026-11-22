---
name: pc-status-win
description: (윈도우) 컴퓨터 상태·사양 브리핑, 업그레이드·램 증설·호환(DDR5 등) 판단
version: 1.0.0
platforms: [windows]
triggers: (컴퓨터|PC|피씨|시스템|내\s?컴).*(상태|사양|스펙|브리핑|어때)|사양|스펙|업그레이드|DDR\d|램\s?(추가|증설|업그레이드)|메인보드|마더보드
---
순서:
1. terminal: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode sysinfo` (메모리를 많이 쓰는 프로그램이 궁금하면 `-Mode topmem`)
2. 업그레이드·호환을 물었으면 아래 사양으로 판단하고, 부품 가격·지원 목록이 필요하면 web_search 한 번.
   이 PC의 정답(제조사 사양, 윈도우·리눅스 같은 PC): 메인보드 MSI MAG B550M MORTAR = DDR4 전용(DDR5 안 됨), 램 슬롯 4개, 최대 128GB,
   AM4 소켓. CPU Ryzen 5 5600X. 그래픽카드 RTX 3060 12GB. 지금 램 약 32GB.
   DDR5를 쓰려면 메인보드·CPU·램을 같이 바꿔야 한다(AM5: B650 이상 + Ryzen 7000 이후).

말하기: 결론 먼저. 상태는 CPU 부하, 메모리 "32기가 중 N기가", 디스크 남은 공간, 많이 쓰는 프로그램 중 물은 것 위주로.
  업그레이드는 "이 메인보드는 DDR4만 돼서 DDR5는 못 써요. 램을 늘리려면 DDR4로…"처럼.
하지 말 것: sysinfo 줄을 그대로 읽기(라벨: 값, 영어 제목), 확인 안 한 이유 짐작("게임 중인가 봐요"), 사양 확인 없이 호환 답하기.
