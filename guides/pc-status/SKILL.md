---
name: pc-status
description: 컴퓨터 상태·사양 브리핑, 업그레이드·램 증설·호환(DDR5 등) 판단
version: 1.0.0
platforms: [linux]
triggers: (컴퓨터|PC|피씨|시스템|내\s?컴).*(상태|사양|스펙|브리핑|어때)|사양|스펙|업그레이드|DDR\d|램\s?(추가|증설|업그레이드)|메인보드|마더보드
---
순서:
1. terminal: `/usr/bin/python3 /home/dan/Hermes_Workspace/pc_helper_linux.py -Mode sysinfo`
2. 업그레이드·호환을 물었으면 메인보드 모델도: `cat /sys/class/dmi/id/board_vendor /sys/class/dmi/id/board_name`
   → 그 모델로 web_search 한 번 ("<메인보드 모델> 지원 메모리" 등).
   이 PC의 정답(제조사 사양): 메인보드 MSI MAG B550M MORTAR = DDR4 전용(DDR5 안 됨), 램 슬롯 4개, 최대 128GB, AM4 소켓. CPU Ryzen 5 5600X. 지금 램 약 32GB.
   DDR5를 쓰려면 메인보드·CPU·램을 같이 바꿔야 한다(AM5: B650 이상 + Ryzen 7000 이후).
3. 판단은 검색 결과와 1·2의 값으로만 한다.

말하기: 상태는 두세 가지만. CPU 부하, 메모리 "32기가 중 11기가", 디스크 남은 공간, GPU를 많이 쓰는 프로그램.
  업그레이드는 결론 먼저: "이 메인보드는 DDR4만 돼서 DDR5는 못 써요. 램을 늘리려면 DDR4로…"
하지 말 것: sysinfo 줄을 그대로 읽기(라벨: 값), 확인 안 한 이유 짐작("게임 중인가 봐요"), 메인보드 확인 없이 호환 답하기.
