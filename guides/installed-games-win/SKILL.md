---
name: installed-games-win
description: (윈도우) 이 PC에 설치된 게임 목록, 게임 용량
version: 1.0.0
platforms: [windows]
triggers: 게임.*(뭐|뭘|목록|깔|설치|있|용량|크기)|(깔린|설치된|깔려\s?있는).*게임|용량.*(얼마|몇)|(스팀|게임).*(밖에|더\s?(없|있)|다른\s?(데|곳|드라이브)|라이브러리)
---
순서:
1. terminal 한 번: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode games` (Steam, Xbox/Microsoft Store, Epic 게임을 함께 보여 준다)
2. 용량을 물었으면: 1의 목록에 나온 **이름 그대로** `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode size -Name "<목록의 이름>"`
3. "그거밖에 없어?"처럼 목록을 의심하면 1을 한 번 더 하고(모든 Steam 라이브러리 폴더와 Xbox·Epic을 다시 본다), 확인한 결과를 말한다
   ("다시 봤는데 스팀에는 그 세 개뿐이에요"). "직접 스팀에서 확인해 볼까요?"처럼 떠넘기지 않는다.

말하기: **1의 결과 줄에 나온 게임 이름만** 말한다(행동 메모의 예시 이름을 쓰지 않는다). 이름은 한국어로 자연스럽게.
  목록이 0개면 "지금은 설치된 게임이 없어요." 한 문장으로 끝.
하지 말 것: 사용자의 질문을 따라 말하기, 앱 목록(-Mode apps)을 게임처럼 말하기, "스팀을 열어볼까요?" 되묻기.
