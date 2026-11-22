---
name: installed-games-win
description: (윈도우) 이 PC에 설치된 게임 목록, 게임 용량
version: 1.0.0
platforms: [windows]
triggers: 게임.*(뭐|뭘|목록|깔|설치|있|용량|크기)|(깔린|설치된|깔려\s?있는).*게임|용량.*(얼마|몇)
---
순서:
1. terminal 한 번: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode games` (Steam, Xbox/Microsoft Store, Epic 게임을 함께 보여 준다)
2. 용량을 물었으면: 1의 목록에 나온 **이름 그대로** `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode size -Name "<목록의 이름>"`

말하기: **1의 결과 줄에 나온 게임 이름만** 말한다(행동 메모의 예시 이름을 쓰지 않는다). 이름은 한국어로 자연스럽게.
  목록이 0개면 "지금은 설치된 게임이 없어요." 한 문장으로 끝.
하지 말 것: 사용자의 질문을 따라 말하기, 앱 목록(-Mode apps)을 게임처럼 말하기, "스팀을 열어볼까요?" 되묻기.
