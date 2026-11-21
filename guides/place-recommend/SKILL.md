---
name: place-recommend
description: 맛집·식당·카페·가게 추천과 위치 찾기 (한국)
version: 1.0.0
platforms: [linux]
triggers: (맛집|식당|카페|국밥|밥집|술집|가게|음식점).*(추천|찾아|어디|알려|있)|(추천).*(맛집|식당|카페|가게)
---
(지난 대화: "네가 찾아보고 추천을 해 줘", "좀 유명한 돼지국밥집 같은 거 없나". 기억으로 답하면 없는 가게를 말한다.)

순서:
1. terminal 한 번: `/home/dan/.hermes/hermes-agent/venv/bin/python /home/dan/Hermes_Workspace/korea_map_helper.py --search "<동네> <음식>" --limit 5`  (동네를 안 말했으면 앞 대화의 동네, 없으면 "수영구")
2. 결과에서 평점이 높은 두세 곳을 고른다.

말하기: 가게 이름 + 평점이나 특징 한두 개를 한 문장씩. "수변최고돼지국밥 민락본점이 평점 4.2로 제일 높아요."
하지 말 것: 기억으로 가게 이름 대기, 주소·전화번호·링크 줄 읽기, "지도에 표시했어요"(소리로만 듣는다).
