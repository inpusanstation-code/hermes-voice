---
name: youtube-play-win
description: (윈도우) 유튜브 채널 들어가기, 채널 최신 영상·숏츠 틀기, 유튜브 끄기
version: 1.0.0
platforms: [windows]
triggers: (유튜브|채널|위폴|유폴|슈카|영상|숏츠|쇼츠).*(틀어|재생|들어가|열어|켜|최신|꺼|닫)
---
(지난 대화에서 "검색 결과만 열지 말고 채널 안에까지 들어가라", "최신 영상 틀라니까 왜 안 틀어"가 여러 번 나왔다.)

순서 — 요청에 맞는 것 하나만, terminal로 한 번:
1. 채널에 들어가 달라: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode channel -Name "<채널 이름>"` (위폴·유폴·위풀은 모두 '위폴')
2. 채널 최신 영상 틀어 달라: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode latest -Name "<채널 이름>"`
3. 숏츠·쇼츠: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode shorts -Name "<채널 이름>"`
4. 유튜브 꺼 달라·닫아 달라: `powershell -NoProfile -ExecutionPolicy Bypass -File "C:/Users/incho/Documents/Hermes_Workspace/pc_helper.ps1" -Mode close -Name "유튜브"`
5. 특정 영상 제목만 알려 달라(틀지 마): web_search로 "<채널> 최신 영상" → 제목만 말한다. 틀지 않는다.

말하기: 결과 한 문장. "위폴 최신 영상 틀었어요." / "유튜브 닫았어요."
하지 말 것: 유튜브 검색 페이지만 열고 끝내기, "틀어 드릴까요?" 되묻기, 명령 출력(주소·경로) 읽기.
