---
name: installed-games
description: 이 PC에 설치된 게임 목록, 게임 용량
version: 1.0.0
platforms: [linux]
triggers: 게임.*(뭐|뭘|목록|깔|설치|있|용량|크기)|(깔린|설치된|깔려\s?있는).*게임|용량.*(얼마|몇)|(스팀|게임).*(밖에|더\s?(없|있)|다른\s?(데|곳|드라이브)|라이브러리)
---
순서:
1. terminal 한 번: `/usr/bin/python3 /home/dan/Hermes_Workspace/pc_helper_linux.py -Mode games`
2. 용량을 물었으면: 1의 목록에 나온 **영어 이름 그대로** `/usr/bin/python3 /home/dan/Hermes_Workspace/pc_helper_linux.py -Mode size -Name "<목록의 이름>"` (한국어로 부르면 못 찾는다: '데이브 더 다이버' → "DAVE THE DIVER")
3. "그거밖에 없어?"처럼 목록을 의심하면 다시 확인한다: `grep '"path"' ~/.local/share/Steam/steamapps/libraryfolders.vdf` (Steam 라이브러리 폴더들) →
   각 폴더의 `steamapps/common`을 `ls`로. 확인한 결과를 말한다("스팀 라이브러리는 한 곳뿐이고 거기엔 그것만 있어요"). 직접 확인해 보라고 떠넘기지 않는다.

말하기: **1의 결과 줄에 나온 게임 이름만** 말한다(행동 메모 예시의 림월드·크림슨 데저트는 예시일 뿐 이 PC에 없다). 이름은 한국어로 자연스럽게. "설치된 게임은 데이브 더 다이버 하나예요." / "데이브 더 다이버는 5.5기가예요."
  목록이 0개면 "지금은 설치된 게임이 없어요." 한 문장으로 끝.
하지 말 것: 사용자의 질문을 따라 말하기, 게임이 아닌 것(Steam Linux Runtime, Proton)을 게임으로 말하기, 앱 목록(-Mode apps)을 게임처럼 말하기, "스팀을 열어볼까요?" 되묻기.
