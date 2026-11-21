---
name: linux-disk-space
description: 리눅스 디스크 용량 부족·정리, 어디가 큰지 찾기
version: 1.0.0
platforms: [linux]
triggers: (디스크|용량|저장\s?공간|하드|SSD).*(부족|꽉|없|모자|정리|비워|확보)
---
1. `df -h / /mnt/windows /mnt/storage` → 어느 디스크가 찼는지. 주 디스크는 `/`(118기가).
2. `du -sh ~/.cache ~/Downloads ~/.local/share/Trash ~/.local/share/Steam 2>/dev/null` → 큰 곳을 찾는다.
3. 정리 후보를 크기와 함께 말하고 **고르게 한다**. 지우는 건 모두 ⚠:
   - ⚠ 휴지통 비우기: `rm -rf ~/.local/share/Trash/files/* ~/.local/share/Trash/info/*`
   - ⚠ 캐시 정리(앱이 다시 만든다, 로그인 정보는 아님): `du -sh ~/.cache/* | sort -h | tail -5`로 큰 것을 보여 주고 사용자가 고른 폴더만 `rm -rf ~/.cache/<폴더>`
   - ⚠ 안 쓰는 게임 지우기는 Steam에서 직접 하라고 안내(명령으로 지우지 않는다)
4. 지운 뒤 1을 다시 돌려 늘어난 공간을 말한다.

하지 말 것: 묻지 않고 지우기, `sudo` 명령, `~/.hermes`·`/mnt/windows` 안을 지우기.
