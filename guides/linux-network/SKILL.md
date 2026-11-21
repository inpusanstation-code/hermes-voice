---
name: linux-network
description: 리눅스에서 인터넷 안 됨·끊김·느림, 와이파이 연결 (NetworkManager)
version: 1.0.0
platforms: [linux]
triggers: (인터넷|와이파이|wifi|네트워크|랜|인터넷\s?연결).*(안|끊|느려|느리|이상|연결)
---
이 PC는 유선(enp42s0)이 기본이다. 한 단계씩 terminal로.

1. `nmcli -t -f DEVICE,TYPE,STATE device status` → ethernet이 connected인지.
2. `ping -c2 -W2 1.1.1.1` → 되면 회선은 정상. 안 되면 4단계.
3. `getent hosts google.com` → 주소가 안 나오면 이름 찾기(DNS) 문제: 5단계.
4. ⚠ 사용자에게 먼저 묻기: "유선 연결을 끊었다 다시 붙일까요? 몇 초 끊겨요." → `nmcli device disconnect enp42s0; sleep 2; nmcli device connect enp42s0`
5. ⚠ 사용자에게 먼저 묻기: "네트워크 관리자를 다시 켤까요?" → `systemctl restart NetworkManager` (관리자 권한이 필요하다고 나오면 사용자에게 직접 하라고 안내)
6. 와이파이를 원하면: `nmcli device wifi list` → 사용자가 고른 이름으로 ⚠ `nmcli device wifi connect "<이름>" --ask`는 비밀번호가 필요하므로 사용자에게 맡긴다.
7. 그래도 안 되면 공유기 재시작을 부탁하고, 안 되면 ask-claude-new-guide.

말하기: 무엇을 확인했고 무엇이 문제인지 한 문장씩. ("인터넷 회선은 되는데 주소 찾는 데서 막혀요.")
