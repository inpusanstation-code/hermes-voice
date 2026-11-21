---
name: linux-no-sound
description: 리눅스에서 소리가 안 남·스피커/TV 소리 이상·음소거 (PipeWire)
version: 1.0.0
platforms: [linux]
triggers: 소리.*(안\s?(나|들|돼)|않|이상|끊)|스피커.*(안|이상)|음소거.*(풀|안)|(티비|TV)\s?소리.*안
---
이 PC는 기본 출력이 LG TV(HDMI)다. 한 단계씩 terminal로, 결과를 보고 다음 단계.

1. `wpctl status | sed -n '/Audio/,/Video/p' | grep -A3 -E 'Sinks'` → `*`가 붙은 줄이 기본 출력. LG TV가 아니면 4단계.
2. `wpctl get-volume @DEFAULT_AUDIO_SINK@` → `[MUTED]`가 있으면 `wpctl set-mute @DEFAULT_AUDIO_SINK@ 0`, 0.2보다 작으면 `wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.6`
3. `systemctl --user is-active pipewire wireplumber pipewire-pulse` → 하나라도 active가 아니면 5단계.
4. ⚠ 사용자에게 먼저 묻기: "기본 출력을 TV로 바꿀까요?" → 1의 LG TV 줄 번호로 `wpctl set-default <번호>`
5. ⚠ 사용자에게 먼저 묻기: "소리 서버를 다시 켤까요? 몇 초 동안 모든 소리가 끊겨요." → `systemctl --user restart pipewire pipewire-pulse wireplumber`
6. 여기까지 해도 안 되면: TV 자체 음소거·입력 확인을 부탁하고, 안 되면 ask-claude-new-guide.

말하기: 단계마다 한 문장("음소거돼 있어서 풀었어요. 지금 들려요?"). 해결되면 "됐어요"를 기다린다.
