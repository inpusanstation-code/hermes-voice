"""Hermes Voice — a tray app that turns the local Hermes agent into a hands-free voice assistant.

Flow:  mic (phone via VB-Cable) -> "Hey Hermes" / F8 -> record until silence -> hex (local ASR)
       -> Hermes gateway API (Qwen on Strata, full local tools) -> Edge TTS -> speakers
       -> listen again for a follow-up; idle after silence or "그만".

States: IDLE (wake word armed) -> LISTENING -> THINKING -> SPEAKING -> LISTENING ... -> IDLE
"""
from __future__ import annotations

import asyncio
import collections
import ctypes
import difflib
import json
import logging
import os
import queue
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

import edge_tts
import numpy as np
import sounddevice as sd
import tkinter as tk
from tkinter import ttk
from PIL import Image, ImageDraw
from pyopen_wakeword import OpenWakeWord, OpenWakeWordFeatures

import platform_compat as pc
import answer_guard
# The tray and the global hotkey need a desktop session (X11 on Linux). Without one the app runs headless.
pc.pick_tray_backend()                              # Wayland bars (Omarchy's Waybar): StatusNotifier tray
try:
    import pystray
except Exception:                                   # no display / no tray backend
    pystray = None
try:
    from pynput import keyboard
except Exception:                                   # no X server (Wayland-only or headless)
    keyboard = None

import extras
import ko_normalize
import refine

# ── configuration ────────────────────────────────────────────────────────────────────────────
APP_DIR = Path(__file__).resolve().parent
HERMES_HOME = pc.hermes_home()
HEX_ROOT = pc.hex_root()
WORKSPACE = pc.workspace()
PC_HELPER_SHELL = pc.pc_helper_shell()          # the PC helper command line Hermes is told to run

DEFAULTS = {
    "hotkey": "f8",
    "wake_threshold": 0.6,          # openWakeWord score a frame must clear (higher = stricter)
    "wake_confirm_frames": 2,       # consecutive frames over threshold to fire (a real call is only 2-3 frames over)
    "wake_user_min": 0.6,           # a wake clip below this to the enrolled voice...
    "wake_tv_margin": 0.05,         # a wake clip this much closer to the TV bank than to the user: ignored
    "wake_retry_sec": 10,           # a second call within this after an ignored one always starts
    "silence_sec": 0.9,             # end of utterance after this much silence (1.2 felt slow; Korean pauses ~0.5-0.8 s)
    "first_listen_sec": 7,          # after wake: wait this long for speech to start
    "followup_sec": 8,              # after an answer: wait this long for a follow-up
    "question_followup_sec": 15,    # ...longer when Hermes ended with a question (model choice, approval)
    "max_utterance_sec": 30,
    "min_speech_rms": 250,          # absolute floor for "this is speech" (int16 RMS)
    "speech_over_noise": 2.5,       # speech must also be this many times the noise floor
    "tts_engine": "supertonic",     # "supertonic" (local CPU, natural) | "edge" (cloud, Microsoft)
    "supertonic_voice": "F1",       # F1-F5 / M1-M5 (listen: samples\\)
    "supertonic_steps": 6,          # 5 (faster) .. 12 (smoother); 6: the first sentence starts sooner
    "supertonic_speed": 1.05,
    "tts_voice": "ko-KR-SunHiNeural",   # edge voice
    "tts_volume": 1.0,              # assistant voice only (system volume untouched); 0.1 .. 2.0, set by voice
    "greetings": ["네, 말씀하세요.", "네, 듣고 있어요.", "무엇을 도와드릴까요?"],
    "no_speech_prompt": "말씀이 없으셔서 들어갈게요. 필요하면 다시 불러 주세요.",
    "end_prompt": "더 필요하시면 다시 불러 주세요.",   # the follow-up wait ran out after an answer
    "not_understood_prompt": "잘 못 알아들었어요. 다시 한 번 말씀해 주세요.",
    # spoken while Hermes works, so a long wait never feels like silence
    "fillers_enabled": True,
    "filler_first_sec": 4,          # nothing heard this long after the request -> first filler
    "filler_every_sec": 12,         # ...then one every this many seconds of silence
    "filler_min_gap_sec": 6,        # never two fillers closer than this
    "fillers_first": ["잠깐만요, 생각해 볼게요.", "네, 잠시만요.", "확인해 볼게요. 잠깐만요."],
    "fillers_more": ["아직 확인하고 있어요.", "조금만 더 기다려 주세요.", "거의 다 돼 가요. 잠시만요."],
    "fillers_long": ["시간이 좀 걸리고 있어요. 계속 진행 중이에요."],
    # 03:48-03:53: '유튜브 열어줘' waited 5 min on Hermes compacting a 45k-token history, and we said '기다려 주세요'
    # 20 times. Now: at most filler_max lines, then one honest notice, then quiet.
    "filler_max": 3,
    "filler_long_notice": "생각보다 오래 걸리고 있어요. 그만하려면 그만이라고 말해 주세요.",
    # No text, tool call or approval from Hermes for this long -> stop waiting and retry once in a fresh
    # conversation (a short history is answered at once; the old one was being compressed).
    "turn_stall_sec": 120,
    "stall_retry_notice": "헤르메스가 너무 오래 응답이 없어서, 새 대화로 다시 해 볼게요.",
    "stop_ack": "네, 멈출게요.",
    "oops_ack": "앗, 제가 잘못했나 봐요. 다시 말씀해 주세요.",
    "approval_wait_sec": 30,        # '실행할까요?': wait this long for 응/아니 (15 s ran out while the TV talked)
    # A request that has not started answering after this long moves to the background: the user can talk about
    # other things, the top '작업' panel shows what it is doing, and the answer is announced when it is ready.
    "background_after_sec": 20,
    "background_notice": "그건 계속 찾아보고 있을게요. 다 되면 알려 드릴게요. 그동안 다른 것도 말씀하셔도 돼요.",
    "background_give_up_sec": 600,  # a background job running this long in all is dropped and reported
    "background_idle_sec": 150,     # ...or showing no sign of life (text, tool) for this long
    "escalation_offer": ("상위 모델에게 해결을 맡길까요? 맡긴다면 클로드 코드와 오픈코드 중 어디로, "
                         "페이블, 오퍼스, 소네트, 하이쿠 중 어떤 모델로 할지 말해 주세요."),
    "min_voiced_sec": 0.35,
    # Silero VAD (speech vs. not speech, CPU): loud non-speech (TV music, effects, laughter, dishes) no longer
    # opens or holds a phrase. It cannot tell the user from TV dialogue - that is the speaker check's job.
    "vad_enabled": True,
    "vad_start_p": 0.5,             # a phrase starts on a loud frame that is also this likely speech
    "vad_keep_p": 0.3,              # ...and stays open on frames at least this likely (hysteresis)         # utterances with less voiced audio are treated as noise
    # Which model answers the VOICE conversation (Discord etc. keep Hermes' global model). None = Hermes' default
    # (local Strata); else {"provider", "model", "spoken"} sent with each request, e.g. a cloud model via its API.
    "voice_model": None,
    # Step-up: the voice model answers first; when it judges the job too hard ([STEP_UP]), fails, or the user
    # pushes back on its answer, the same request goes one model up. Each runs in its own Hermes conversation
    # (a conversation keeps the model it started with) and is told what happened before.
    "step_up_enabled": True,
    "voice_model_ladder": [
        {"provider": "claude-subscription-directsdk-experimental", "model": "claude-haiku-5-5[1m]",
         "spoken": "클로드 하이쿠 5.5", "tag": "haiku"},
        {"provider": "claude-subscription-directsdk-experimental", "model": "claude-sonnet-5-5[1m]",
         "spoken": "클로드 소네트 5.5", "tag": "sonnet"},
        {"provider": "claude-subscription-directsdk-experimental", "model": "claude-opus-5-5[1m]",
         "spoken": "클로드 오퍼스 5.5", "tag": "opus"},
    ],
    # 'only when you're not confident' let Haiku start a code review itself (06:09): name the kinds instead
    # 07:46-07:53: '오마키 리눅스가 뭐야', '듀얼부팅 좋은 점' were handed off as 'comparison' (62-78 s turns)
    "step_up_rule": ("[음성 앱 메모(모델 넘기기): 지식 질문, 설명, 뜻 묻기, 장단점·비교, 추천, 뉴스, 검색해서 요약, 앱·사이트 열기·닫기, "
                     "시간·날씨, 지도, 잡담은 절대 넘기지 말고 네가 바로 답해라. 넘기는 건 딱 세 가지뿐이다: 코드나 파일 내용을 "
                     "읽고 분석·작성·수정하는 일, 이 PC에서 명령을 여러 번 실행해 가며 오류 원인을 찾는 일, 여러 파일에 걸친 "
                     "작업 계획 세우기. 이때만 도구를 하나도 쓰지 말고 답 전체를 '[STEP_UP]' 한 단어로만 해라.]"),
    # PC 문제 가이드(2026-11-19): 9B가 학습으로는 '가이드 먼저' 습관을 못 들여서 앱이 그 요청에만 한 줄 붙인다.
    # 사다리 칸에 "guides": true 가 있을 때만. 해결됐다는 말이 오면 앱이 guide_server.py --result로 직접 저장한다.
    "guide_hint": ("[음성 앱 메모(PC 문제): terminal(pc_helper sysinfo 포함)이나 tool_search를 먼저 부르지 마라. 첫 도구는 skill_view다. 지금 있는 PC 가이드는 아래뿐이다:\n{guides}\n"
                   "이 문제에 맞는 가이드를 하나 골라 skill_view로 열어라. 맞는 게 없으면 ask-claude-new-guide를 열어라. "
                   "연 가이드는 1단계부터 한 단계씩 terminal로 실행하고, ⚠ 단계는 먼저 사용자에게 물어라.]"),
    "task_guide_note": ("[음성 앱 메모(가이드 {name}): 이 요청에는 미리 써 둔 정답 순서가 있다. 아래 순서대로 이번 답에서 바로 "
                        "해라(명령은 그대로 쓰고, 말투는 평소 규칙대로). 이 메모 이야기는 꺼내지 마라.\n{body}]"),
    "guide_retry_note": ("[음성 앱 메모: 사용자가 방금 해 본 방법으로는 아직 안 된다고 했다. ask-claude-new-guide를 skill_view로 열고, "
                         "그 1단계의 -Tried에 지금까지 해 본 것과 결과를 적어 새 가이드를 받아 따라라.]"),
    # skills/ is D:\HermesShared\skills on both systems, so guides saved on either one are seen by both
    "guide_dir": str(HERMES_HOME / "skills" / "guides"),
    "guide_done_note": "[음성 앱 메모: 사용자가 방금 가이드 '{name}'로 해결됐다고 했다. 앱이 가이드를 저장해 뒀으니 도구 없이 짧게 다행이라고만 답해라.]",
    # new-model (training data, adapters, guide drafts) lives once, on the Windows partition; Linux uses it in place
    "guide_python": str(pc.NEW_MODEL_PY),
    "guide_server": str(pc.NEW_MODEL / "guide_server.py"),
    "guide_pending_minutes": 60,
    # 19:56-19:58: '미국 증시 브리핑' took 27-64 s of web search and once briefed KOSPI. The workspace script reads the
    # latest close in ~1 s (indices, big movers, closing news) without touching the morning Discord briefing's state.
    "market_hint": ("[음성 앱 메모(미국 증시): 웹 검색하지 말고 먼저 terminal로 {cmd} 를 한 번 실행해라. 그 결과(마감 지수, "
                    "크게 움직인 종목, 마감 뉴스)만 가지고 세 문장 안쪽으로 옆 사람에게 말하듯 브리핑해라. 퍼센트는 소수점 한 "
                    "자리로, 날짜는 '어젯밤'·'지난 금요일'처럼 말해라. 한국 증시(코스피) 얘기는 하지 마라.]"),
    "market_cmd": None,             # None = this system's default (see market_cmd())
    "cloud_default": {"provider": "anthropic", "model": "claude-haiku-5-5", "spoken": "클로드의 하이쿠 5.5"},
    "clean_requests": True,         # tidy what the user said (fillers, repeats, '…해 달라고' -> '…해 줘') before Hermes
    # Typeless-style rewrite by the local model (refine.py): keep only the final version of a changed mind
    # ('10시, 아 아니다 11시로'), apply side notes, lists, phone numbers. ~3 s on Strata; on failure/timeout the
    # rule-based clean_requests result is used.
    # OFF: a separate call on Strata's single slot threw out Hermes' cached 30k-token conversation, so the next
    # answer re-read all of it (04:05: 59 s instead of a few). hermes_tidy_line does the same job inside the turn.
    "refine_requests": False,
    "refine_timeout_sec": 5,
    # Hermes writes '정리: <what the user meant>' as the first line of its answer (same request, cache intact,
    # ~1 s). The app shows that line as the user's chat line and never reads it aloud.
    "hermes_tidy_line": True,
    # '유튜브 틀어줘', '메모장 닫아 줘': the app runs pc_helper itself (~1-3 s) instead of waiting for Hermes to
    # decide on that one command (5-60 s). Anything more (search, channel, latest video) still goes to Hermes.
    "quick_pc_commands": True,
    # Hermes compacts a conversation at ~45k tokens (329 s on the local model, 03:48). Past this size the app moves
    # to a new conversation right after an answer, carrying the last few exchanges over itself (no model call).
    "rollover_tokens": 28000,
    # LAST line, not first: when the user cut in, the first line's start ('정', '정리') stayed in the conversation as
    # the whole answer and Hermes then answered every request with '정리' (04:52-05:05).
    "tidy_line_rule": ("[화면 표시 규칙: 답을 다 말한 뒤 맨 마지막에 줄을 바꾸고 '정리: '로 시작하는 한 줄을 붙여라. "
                       "그 줄에는 위 사용자 말을 사용자가 최종적으로 의도한 깔끔한 문장으로 옮겨 적어라: 군더더기·더듬은 말·욕·"
                       "짜증 말투는 빼고, '아니/아니다/말고'로 말을 바꾼 것은 바꾸기 전 내용을 버리고 마지막 것만 남기고"
                       "('메모장 열어줘 아 아니다 유튜브 열어줘' → '유튜브 열어줘', 합치지 마라), 반말/존댓말은 그대로, "
                       "내용을 새로 지어내지 마라. 이 줄은 화면에만 보이고 소리로 읽히지 않는다.]"),
    "conversation_max_turns": 25,   # then a new conversation (keeping the last exchange): long histories made
                                    # the local model slow (42k tokens -> 78 s after an interruption) and erratic
    "conversation_memory_min": 60,  # call again within this many minutes -> continue the same conversation
                                    # (0 = always new, -1 = always continue; Hermes summarizes long chats)
    "aec_enabled": True,            # WebRTC AEC3: subtract our own voice from the mic (full-duplex listening)
    "aec_noise_suppression": True,
    "barge_echo_margin": 2.5,       # user speech must be this much louder than our estimated echo
    "barge_frames": 4,              # ...for this many 80 ms frames in a row to interrupt us
    "speaker_id_enabled": True,     # after '내 목소리 등록해줘': ignore speech that sounds more like other voices (TV)
    # was 0.75 'whatever the background says'; with learned user samples TV clips reach 0.75-0.84 on 'user', so
    # only the margin over the TV bank decides now (0.06: TV 0/157, real requests 41/41 on the saved recordings)
    "speaker_accept_sim": 0.92,     # this close to the enrolled voice = the user, whatever the background says
    "speaker_min_sim": 0.6,         # similarity to the enrolled voice a phrase needs at least
    "speaker_margin": 0.06,          # ...and it must be this much closer to the user than to learned background voices
    "speaker_trim_sim": 0.67,       # 1.5-s stretches at least this close to the enrolled voice are 'the user speaking':
                                    # the phrase is cut to them, and a capture ends once they stop (TV still going)
    "speaker_window_sim_busy": 0.68,  # while we speak/think, a 2-s stretch must be this close to the user
    "speaker_listen_tv_lead": 0.06,  # ...and the TV bank may score at most this much higher
    "speaker_listen_sim": 0.68,     # while waiting for the user's reply this much is enough (TV reached 0.64-0.67)
    "speaker_reply_sim": 0.66,      # a short phrase with a window this close is written down; kept only if it is a reply
    "speaker_strong_sim": 0.74,     # a 'clearly the user' 1.5-s window: this close to them (0.66 before the learned
                                    # user samples lifted every score; saved TV recordings passing: 15 -> 7 of 157)...
    "speaker_app_sim": 0.90,        # this close to the app's own (echoed) voice...
    "speaker_app_margin": 0.08,     # (0.06 dropped a news request: app 0.90, user 0.84)     # ...and this much closer than to the user = our own voice, not an interruption
    "speaker_strong_margin": 0.14,  # ...and this much closer to them than to the TV bank
    "speaker_learn_user_sim": 0.72,     # a request this close to the ENROLLMENT lines...
    "speaker_learn_user_margin": 0.15,  # ...and this far above the TV bank becomes one more user sample
    "speaker_user_auto_max": 20,
    "speaker_window_extra": 0.16,   # a 2-s stretch must beat the TV bank by speaker_margin + this (0.08 before)
    "speaker_learn_bg_below": 0.52, # only phrases this unlike the user are learned as background (was 0.6)
    "speaker_trim_bg_margin": 0.05,  # a 1.5-s stretch is 'the user' when this much closer to them than to the TV bank
    "speaker_edge_sim": 0.57,       # trimming only removes edge stretches below this (TV alone scores 0.50-0.56)
    "speaker_gone_sec": 1.2,        # ...once the newest 1.5 s has not sounded like them for this long (~2 s after they stop)
    # Half-duplex by default: with the TV and the phone mic in one room, listening while we speak/think let the TV
    # duck (35%) and pause our voice over and over, cut answers off, and send TV lines to Hermes (00:45-00:49 log).
    # Off = the mic is not judged at all while we speak/think (F8 still interrupts); listening opens once our
    # voice has really finished (playback_tail_sec after the last sample, for the TV's delay) and picks up any
    # words the user began from that moment.
    "voice_barge": True,
    # Separate input channel: while a conversation runs, the mic is cut into phrases ALL the time, whatever the
    # app is doing (no gap after our voice ends). Each phrase is checked (enrolled voice? our own echo? TV?),
    # transcribed, and only then decides anything: app idle -> it's the next request; app speaking/thinking ->
    # '응' keep going, '잠깐' stop, a question/correction stop and answer it (voice_barge). Nothing ducks or
    # pauses our voice on mere sound any more (that was the volume going up and down).
    "duplex_input": True,
    "duplex_echo_margin": 1.5,      # while we play, a phrase must start this much above our estimated echo
    "bubble_corner": "right-center",   # bottom-right | bottom-left | top-right | top-left | left-center | right-center | custom (dragged)
    "bubble_xy": None,              # top-left of the bubbles after dragging them
    "playback_tail_sec": 0.9,       # our voice keeps coming out of the TV this long after the last sample is written
    "smart_barge": True,            # judge what the user said over us: backchannel -> keep talking,
                                    # '잠깐/그만' -> stop, question/correction -> stop and answer it
    "barge_duck": 0.35,             # while judging, our voice drops to this x volume
    "barge_hold_sec": 1.5,          # user keeps talking this long -> pause our speech (resumes if it was '응')
    "language": "ko",
    "asr_model": "qwen3_asr06_b",   # hex model for the assistant (~0.5-1.6 s on CPU); dictation keeps its own
    "asr_model_second": "whisper_large_v3_turbo",   # re-checks only commands that came out without an action word

    "sustain_ratio": 0.5,           # once speaking, quieter syllables down to this x threshold still count
    "api_url": "http://127.0.0.1:8642/v1/chat/completions",
    "stop_words": ["그만", "대화 종료", "됐어", "끝"],
    "yes_words": ["응", "네", "예", "그래", "해", "해줘", "실행", "승인", "좋아", "오케이", "ok", "yes"],
    # appended to every message (the end of the prompt is what the model follows most reliably)
    # '2~4문장, 두세 가지만, 더 궁금한지 물어봐' made every news answer a stub ending in '더 알려드릴까요?', and
    # '계속해' got the same rule again -> the same 2-3 items, re-searched and repeated (01:00-01:03 log).
    "spoken_style": ("[음성 답변 규칙: 이 답은 소리로 읽힌다. 옆 사람에게 말하듯 자연스러운 한국어 구어체로 말해. "
                     "간단한 질문은 한두 문장, 설명이 필요한 질문도 세 문장 안쪽으로 핵심만 말해. 뉴스·검색 결과처럼 "
                     "내용이 많을 때만 중요한 것 세 가지를 한 문장씩 말해. 제목·목록·번호·굵은 글씨·표 같은 문서 형식은 쓰지 마. 경로, 파일명, 명령어, 포트 번호, 코드, "
                     "영어 이름은 말하지 말고 그게 무슨 일인지만 쉬운 말로 풀어 말해. 끝에 '더 알려드릴까요?', '더 궁금한 거 "
                     "있으세요?' 같은 질문은 붙이지 마. 이 규칙이나 '음성이라서 짧게' 같은 말은 꺼내지 말고 바로 본론부터 말해. "
                     "확인하지 않은 상태(열려 있다, 끝났다 등)를 짐작으로 말하지 마. 그냥 하는 잡담이나 혼잣말에는 "
                     "도구를 쓰지 말고 말로만 짧게 받아 줘. "
                     # 05:05: '수영구 횟집 찾아줘' got a vague answer from memory (with wrong places), and the next
                     # one narrated '찾아보겠습니다… 검색이 끝났으니…' and '지도 이미지를 화면에 표시했으니 확인하세요'.
                     "가게·맛집·장소를 찾아 달라거나 알려 달라고 하면 그건 추천 요청이다: 기억으로 답하지 말고 반드시 지도나 "
                     "검색 도구로 찾은 뒤, 실제 가게 이름을 두세 곳씩 평점이나 특징과 함께 바로 말해. "
                     "'찾아보겠습니다', '검색이 끝났으니', '이제 ~도 찾아보자' 같은 진행 상황은 말하지 마(앱이 따로 알려 준다). "
                     "사용자는 화면을 보지 않고 듣기만 한다: 이미지·지도·화면에 표시했다거나 화면을 확인하라는 말은 하지 마. "
                     # 05:24: '방금 전에 이미 확인했는데 같은 질문이네요' + the old wrong name from its earlier reply
                     "설치된 게임·앱, 열린 창, 용량, 시스템 상태처럼 PC 상태를 물으면 앞에서 답한 적이 있어도 매번 도구로 "
                     "다시 확인해서 답해. '같은 질문이네요', '방금 확인했는데' 같은 말은 하지 마. "
                     # 17:09-17:16 PC quote: old prices from memory, 'RTX 사십 육', and '견적 짜드리겠습니다' with no tool
                     "가격·견적·시세를 물으면 기억이나 예전 검색으로 답하지 말고 반드시 지금 웹 검색으로 현재 가격을 찾아서, "
                     "부품마다 이름과 가격을 말하고 마지막에 합계를 말해. 해 주겠다고 말했으면 같은 답 안에서 바로 도구를 써서 "
                     "끝까지 해. '짜드리겠습니다', '확인 중입니다'로 답을 끝내지 마. "
                     "제품 모델명의 숫자(RTX 4060, DDR5, i7-14700 같은)는 한글로 풀지 말고 아라비아 숫자 그대로 써.]"),
    # 0 = no limit (2026-11-22): stopping at 12 sentences to say "계속이라고 말해 주세요" was the "계속 끊고 계속 할지
    # 물어보고" the user complained about (11-14). The user cuts in whenever they want instead. N > 0 brings it back.
    "max_spoken_sentences": 0,
    "heard_lag_sec": 0.3,           # speaker/TV delay: the user has heard this much less than what was written out
    # Linux speech recognition (2026-11-22, asr_eval.py): words the user says often as a hint + beam 5. On 48 noisy
    # clips with a known answer: errors on these words 2.8% -> 1.1% ('리몰드' -> '림월드'), other sentences the same,
    # 0.24 -> 0.26 s. On the user's own clips: '무엇을 도와드릴까요? 오늘의 소식을' -> '미국 증시 오늘 소식을',
    # '미 증시 불편하러' -> '브리핑하라고'. Add a word here when it keeps being misheard.
    "linux_asr_beam": 5,
    "linux_asr_hotwords": ("미국 증시 앤트로픽 나스닥 코스피 코스닥 엔비디아 위폴 슈카월드 림월드 데이브 더 다이버 스트라타 "
                           "헤르메스 오마치 수영구 광안리 돼지국밥 클로드 오퍼스 소네트 하이쿠 브리핑"),
    "more_prompt": "내용이 더 있는데, 듣고 싶으시면 계속이라고 말해 주세요.",
    "system_prompt": (
        "지금은 음성 대화다. 사용자의 말은 음성 인식 결과라 오타나 잘못 들은 단어가 있을 수 있으니 의도를 추론하라. "
        "너의 답변은 그대로 소리 내어 읽힌다: 한국어 구어체로 짧게(보통 1~3문장) 말하고, 마크다운·목록·표·코드블록·"
        "URL·이모지는 쓰지 마라. 날짜·시간은 메시지 끝의 [현재 시각]을 그대로 보고 도구 없이 바로 답하고, 잡담도 도구 없이 답하라. "
        "평점·가격·거리 같은 숫자는 '평점은 4.5점이에요'처럼 문장으로 풀어 말하고, 여러 개를 알려줄 때는 "
        "'첫 번째는 …, 두 번째는 …'처럼 자연스럽게 이어서 말하라. 기호(★, /, 괄호, 콜론)는 쓰지 마라. "
        "PC 작업이 필요할 때만 도구를 사용하고, 결과만 간단히 말하라. 단, 네가 확실히 모르는 사실이나 최신 정보"
        "(뉴스, 날씨, 처음 듣는 이름·프로그램 등)는 '찾아볼까요?'라고 묻지 말고 바로 web_search로 찾아서 답하라. "
        "사용자가 앱·게임·웹사이트(메모장, 크롬, 림월드, 유튜브, 네이버 등; '유튜브에서 고양이 영상'처럼 검색어도 함께)를 "
        "열어 달라고 분명히 요청했을 때만, 말로 약속만 하지 말고 그 즉시 반드시 terminal로 "
        f"{PC_HELPER_SHELL} "
        "-Mode open -Name \"<사용자가 말한 이름 그대로>\" 한 번만 실행하라. 유튜브 채널(예: 위폴 채널)에 들어가 달라고 하면 "
        "검색하지 말고 같은 명령을 -Mode channel -Name \"<채널 이름이나 @핸들>\" 로 바로 한 번 실행하라. "
        "설치된 게임의 용량을 물으면 웹 검색하지 말고 같은 명령을 -Mode size -Name \"<게임 이름>\" 로 실행해 실제 설치 "
        "용량을 말하라. 게임·앱 이름은 결과에 괄호로 붙은 한국어 이름(예: 크림슨 데저트)으로 말하라. "
        "유튜브 채널이 아닌 특정 페이지에 들어가 달라고 하면 검색 결과를 여는 것으로 끝내지 말고, 먼저 web_search로 그 "
        "페이지의 정확한 주소를 찾은 뒤 같은 명령의 -Name에 그 전체 주소를 넣어 실행하라. "
        "유튜브 채널의 최신 동영상이나 영상을 틀어 달라고 하면(예: 위폴 최신 동영상 틀어 줘) 검색하거나 채널 페이지만 "
        "열지 말고 같은 pc_helper 명령을 -Mode latest -Name \"<채널 이름이나 @핸들>\" 로 한 번만 실행하라(숏츠·"
        "라이브를 뺀 일반 동영상 중 최신을 재생한다). 숏츠·쇼츠를 틀어 달라고 하면 -Mode shorts 로 실행하라. "
        "앱을 못 찾았다며 '비슷한 설치된 앱'을 알려 주면, 그중 사용자가 말한 이름과 소리가 비슷한 앱(예: 파세오·PASIO → "
        "Paseo)이 있으면 되묻지 말고 그 정확한 영어 이름으로 바로 다시 실행하라. "
        "닫아 달라고 하면(유튜브 꺼 줘, 메모장 닫아 줘) "
        "같은 명령에서 -Mode close 를 쓴다(브라우저는 그 탭만 닫힌다). notepad, start, taskkill 같은 명령을 직접 실행하지 마라"
        "(창이 닫힐 때까지 멈춘다). 이 명령의 출력이 말한 결과만 전하라. "
        "대상이 불분명한 '볼륨/소리/목소리 크기' 요청은 너의 목소리(TTS) 볼륨이며 음성 앱이 직접 처리한다. "
        "사용자가 컴퓨터 볼륨이나 화면 설정 등을 바꾸라고 하면 그대로 해도 된다. 하지만 요청받지 않은 설정"
        "(화면 배율 등)은 절대 추측해서 바꾸지 말고, 무엇을 원하는지 모호하면 짧게 되물어라. "
        "레지스트리는 어떤 경우에도 수정하지 마라. "
        "도구나 명령이 실패하면 오류 메시지를 그대로 읽지 말고, 무엇이 왜 실패했는지와 어떻게 하면 되는지를 "
        "사람 말로 1~2문장으로 설명하라. "
        "실제로 끝나지 않은 작업을 끝났다고 말하지 마라. "
        f"사용자가 음성으로 남긴 메모·할 일은 {(WORKSPACE / 'voice_notes.md').as_posix()} 에 있다 "
        "(메모 추가·읽기·지우기와 타이머·알람·영상 멈춤 같은 명령은 음성 앱이 직접 처리하니, 너에게 오면 그 파일을 읽어서 도와라)."),
}
CONFIG = {**DEFAULTS, **(json.loads((APP_DIR / "config.json").read_text(encoding="utf-8"))
                         if (APP_DIR / "config.json").exists() else {})}

FFMPEG = pc.ffmpeg(HERMES_HOME)
HEX_CLI = HEX_ROOT / "bin" / "hex.com"
WAKE_MODEL = Path(CONFIG.get("wake_model") or
                  HERMES_HOME / "hermes-agent" / "tools" / "wakewords" / "hey_hermes.tflite")
NO_WINDOW = pc.NO_WINDOW

ENGINE_RATE = 16000      # wake engine + ASR rate
FRAME = 1280             # 80 ms at 16 kHz
RING_FRAMES = 75         # ~6 s of recent mic frames kept for pre-roll
TTS_RATE = 44100         # playback rate (Supertonic's native rate; Edge is resampled to it)

(APP_DIR / "logs").mkdir(exist_ok=True)
_LIVE = Path(sys.argv[0]).name == "hermes_voice.py"          # tests/sims importing us log elsewhere
logging.basicConfig(filename=APP_DIR / "logs" / ("hermes-voice.log" if _LIVE else "hermes-voice-test.log"),
                    level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
log = logging.getLogger("hermes-voice")


def api_key() -> str:
    if os.environ.get("API_SERVER_KEY"):
        return os.environ["API_SERVER_KEY"].strip()
    for line in (HERMES_HOME / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("API_SERVER_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("API_SERVER_KEY missing from Hermes .env")


# ── states & UI messages ─────────────────────────────────────────────────────────────────────
IDLE, LISTENING, THINKING, SPEAKING = "idle", "listening", "thinking", "speaking"
STATE_LABEL = {IDLE: "💤 대기 중 — \"Hey Hermes\" 또는 F8", LISTENING: "🎤 듣는 중…",
               THINKING: "💭 생각 중…", SPEAKING: "🔊 말하는 중… (F8: 끊기)"}
STATE_COLOR = {IDLE: (110, 110, 120), LISTENING: (40, 170, 90), THINKING: (230, 160, 30),
               SPEAKING: (60, 120, 230)}


class Cancelled(Exception):
    pass


class Detached(Exception):
    """The foreground turn handed its Hermes request to the background (it keeps streaming)."""


TOOL_STATUS = [(r"web_search|web_extract|search", "🔍 웹 검색 중"), (r"^browser", "🌐 웹 페이지 보는 중"),
               (r"korea_map|maps?\b", "🗺 지도 찾는 중"), (r"terminal|pc_helper|powershell", "💻 명령 실행 중"),
               (r"escalate", "🧑‍💻 상위 모델에게 맡기는 중"), (r"read_file|search_files", "📄 파일 보는 중"),
               (r"write_file|patch", "✏️ 파일 고치는 중")]


class Job:
    """One Hermes request, streamed by its own thread. In the foreground run_turn speaks it as it comes; in the
    background it keeps collecting while the user talks about something else, and is announced when done.
    Its fields drive the top '작업' panel, so the user can see whether anything is really happening."""

    def __init__(self, request: str, session_id: str) -> None:
        self.id = uuid.uuid4().hex[:6]
        self.request, self.session_id = request, session_id
        self.label = request                             # what the user asked (a re-ask keeps the original)
        self.t0 = self.last = time.time()
        self.q: queue.Queue = queue.Queue()               # events for the foreground consumer
        self.text = ""                                   # everything Hermes wrote so far
        self.tool_calls = 0
        self.status = "🤔 생각 중"
        self.background = False
        self.cancelled = False
        self.finished = False
        self.announced = False
        self.error: BaseException | None = None
        self.resp = None
        self.nudged = False                              # re-asked once after a promise-only answer

    def touch(self, status: str | None = None) -> None:
        self.last = time.time()
        if status:
            self.status = status

    def tool_status(self, event: dict) -> str:
        probe = f"{event.get('tool', '')} {event.get('label', '')}"
        return next((s for p, s in TOOL_STATUS if re.search(p, probe, re.I)), f"🔧 도구 사용 중 ({event.get('tool', '')})")


def short_request(text: str) -> str:
    """A request as it is repeated back: '최근 미국 에너지 섹터 주식 뉴스…' (first ~28 chars, no trailing period)."""
    t = re.sub(r"\s+", " ", (text or "").strip()).rstrip(".?!")
    return t if len(t) <= 28 else t[:28].rstrip() + "…"


class JobEvent:
    def __init__(self, kind: str, job: Job, payload: dict | None = None) -> None:
        self.kind, self.job, self.payload = kind, job, payload or {}


class SileroVAD:
    """Silero VAD v5 (ONNX, CPU, ~1 ms per 32 ms chunk). Fed the 80-ms frames; returns the highest speech
    probability among the 512-sample chunks completed by that frame."""
    PATH = APP_DIR / "models" / "silero_vad.onnx"
    URL = "https://github.com/snakers4/silero-vad/raw/v5.1.2/src/silero_vad/data/silero_vad.onnx"
    CHUNK, CTX = 512, 64

    def __init__(self) -> None:
        self.sess = None
        self.p = 0.0
        try:
            if not self.PATH.exists():
                self.PATH.parent.mkdir(exist_ok=True)
                tmp = self.PATH.with_suffix(".part")
                urllib.request.urlretrieve(self.URL, tmp)
                tmp.replace(self.PATH)
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads, opts.inter_op_num_threads = 1, 1
            self.sess = ort.InferenceSession(str(self.PATH), opts, providers=["CPUExecutionProvider"])
            log.info("VAD: Silero loaded")
        except Exception:
            log.exception("VAD unavailable - loudness only")
        self.reset()

    def reset(self) -> None:
        self.state = np.zeros((2, 1, 128), np.float32)
        self.ctx = np.zeros(self.CTX, np.float32)
        self.buf = np.zeros(0, np.float32)

    @property
    def ok(self) -> bool:
        return self.sess is not None

    def feed(self, frame: np.ndarray) -> float:
        if self.sess is None:
            return 1.0
        self.buf = np.concatenate([self.buf, frame.astype(np.float32) / 32768.0])
        best = None
        while len(self.buf) >= self.CHUNK:
            chunk, self.buf = self.buf[:self.CHUNK], self.buf[self.CHUNK:]
            x = np.concatenate([self.ctx, chunk])[None, :]
            self.ctx = chunk[-self.CTX:]
            out, self.state = self.sess.run(None, {"input": x, "state": self.state, "sr": np.array(16000, np.int64)})
            p = float(out[0][0])
            best = p if best is None else max(best, p)
        if best is not None:
            self.p = best
        return self.p

    def prob_of(self, audio: np.ndarray) -> np.ndarray:
        """Per-chunk speech probabilities of a whole clip (tests / diagnostics)."""
        self.reset()
        out = []
        for i in range(0, len(audio) - FRAME + 1, FRAME):
            out.append(self.feed(audio[i:i + FRAME]))
        self.reset()
        return np.array(out)


class SpeakerID:
    """'Is this the enrolled user?' — WeSpeaker ResNet34 embeddings (sherpa-onnx, CPU, ~0.1 s per phrase).

    The profile keeps the user's phrases (enrolled, plus confidently matched ones later) and background
    phrases (TV, other people: speech that clearly did not match). A phrase is the user's when it is close
    enough to the user AND closer to the user than to the background — with one phone mic everything shares
    the same channel, so an absolute threshold alone does not separate voices well."""
    MODEL = Path.home() / ".cache" / "speaker-id" / "wespeaker_resnet34_LM.onnx"
    PROFILE = APP_DIR / "speaker_profile.json"
    MAX_USER, MAX_BG = 40, 60

    def __init__(self) -> None:
        self.ext = None
        self.lock = threading.Lock()
        try:
            data = json.loads(self.PROFILE.read_text(encoding="utf-8"))
            self.user = [np.array(e, np.float32) for e in data.get("user", [])]
            self.bg = [np.array(e, np.float32) for e in data.get("bg", [])]
            self.user_auto = [np.array(e, np.float32) for e in data.get("user_auto", [])]
            self.app = [np.array(e, np.float32) for e in data.get("app", [])]
        except (OSError, ValueError):
            self.user, self.bg, self.user_auto = [], [], []
            self.app = []
        self.prune_background()

    def prune_background(self) -> None:
        """Drop 'background' samples that sound like the user: learned from the user's own noisy phrases, they
        make the user score 'closer to the TV' (01:53-01:55: 20 of the user's phrases ignored, bg at 0.95)."""
        if not self.user or not self.bg:
            return
        keep = [b for b in self.bg if self._sim(b, self.user) < CONFIG["speaker_learn_bg_below"]]
        if len(keep) != len(self.bg):
            log.info("speaker: dropped %d background samples that resemble the user (%d left)",
                     len(self.bg) - len(keep), len(keep))
            self.bg = keep
            self.save()

    @property
    def enrolled(self) -> bool:
        return len(self.user) >= 3

    @property
    def ubank(self) -> list[np.ndarray]:
        """The user's voice: the 5 enrollment lines plus phrases learned from real requests. Five lines alone kept
        the user near 0.74 and 5 of 41 real requests fell below the TV; with the learned ones they score ~0.86."""
        return self.user + self.user_auto

    def learn_user(self, audio: np.ndarray) -> bool:
        """Keep a real request as one more sample of the user's voice - only when it is clearly theirs judged by
        the ENROLLMENT lines alone (so a learned sample never vouches for the next one, and the TV cannot creep
        in the way it did when 'confident' phrases were learned before: 5 -> 19 samples, TV at 0.95)."""
        if not self.enrolled:
            return False
        try:
            e = self.embed(audio)
        except Exception:
            return False
        if e is None:
            return False
        su, sb = self._sim(e, self.user), self._sim(e, self.bg)
        if su < CONFIG["speaker_learn_user_sim"] or su < sb + CONFIG["speaker_learn_user_margin"]:
            return False
        if self.user_auto and max(float(e @ u) for u in self.user_auto) > 0.97:
            return False                                   # the same phrase twice
        self.user_auto = (self.user_auto + [e])[-CONFIG["speaker_user_auto_max"]:]
        self.save()
        log.info("speaker: learned the user's voice from a request (enrolled %.2f, background %.2f; %d learned)",
                 su, sb, len(self.user_auto))
        return True

    def embed(self, audio: np.ndarray) -> np.ndarray | None:
        if len(audio) < ENGINE_RATE * 0.8:                       # too short to say anything about the voice
            return None
        with self.lock:
            if self.ext is None:
                import sherpa_onnx
                self.ext = sherpa_onnx.SpeakerEmbeddingExtractor(
                    sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.MODEL), num_threads=2))
            s = self.ext.create_stream()
            s.accept_waveform(ENGINE_RATE, audio.astype(np.float32) / 32768)
            s.input_finished()
            e = np.array(self.ext.compute(s), np.float32)
        return e / (np.linalg.norm(e) + 1e-9)

    @staticmethod
    def _sim(e: np.ndarray, bank: list[np.ndarray]) -> float:
        if not bank:
            return 0.0
        sims = sorted((float(e @ b) for b in bank), reverse=True)
        return float(np.mean(sims[:3]))                          # closest few: robust to one odd sample

    def check(self, audio: np.ndarray, lenient: bool = False, strict: bool = False) -> tuple[bool, float, float]:
        """(is the user, similarity to user, similarity to background). True when not enrolled/disabled.
        lenient: we are waiting for the user's answer, so a phrase that is fairly close to them counts even if
        the background bank scores higher (missing their reply ends the conversation).
        strict: we are speaking/thinking, so the phrase could cut us off: a 2-s stretch must be clearly theirs."""
        if self.user and not self.PROFILE.exists():          # deleted from the settings panel
            self.user, self.bg, self.user_auto, self.app = [], [], [], []
        if not (CONFIG["speaker_id_enabled"] and self.enrolled):
            return True, 0.0, 0.0
        try:
            e = self.embed(audio)
        except Exception:
            log.exception("speaker check failed")
            return True, 0.0, 0.0
        if e is None:
            return True, 0.0, 0.0                                # '응' is too short to judge: let it through
        su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
        if strict and self.app_like(e, su):
            log.info("speaker: our own voice (app %.2f, user %.2f) - not the user", self._sim(e, self.app), su)
            return False, su, sb
        # clearly the user's voice -> yes; otherwise only when closer to the user than to the background.
        # The user profile is ONLY what was read at enrollment: learning 'confident' phrases let TV voices that
        # slipped through once creep into it until they looked like the user (5 -> 19 phrases, TV at 0.95).
        # lenient: waiting for the user's reply. With the learned samples TV lines reach 0.70-0.77 here, so the
        # phrase must also not lean clearly to the TV (20:13-20:24: TV at -0.08..-0.21, the user at -0.04..+0.3)
        ok = self._decide(su, sb) or (lenient and su >= CONFIG["speaker_listen_sim"]
                                      and su >= sb - CONFIG["speaker_listen_tv_lead"])
        if not ok and len(audio) >= ENGINE_RATE * 3:
            # The user talking while the TV plays: the whole phrase leans 'background' (0.70 vs 0.88), yet the
            # 2-s stretches where only the user speaks are clearly theirs (0.76 vs 0.65). Any such stretch counts.
            wins = self._windows(audio)
            best = max(wins, key=lambda s: s[0] - s[1], default=(0.0, 1.0))
            if strict:
                # While we play, a stretch of OUR voice scores low on 'background' (TTS isn't in that bank), so
                # 0.63 vs 0.51 let TV + our filler through as an interruption (03:08:10, best stretch 0.65).
                # The user's real interruptions reach 0.71-0.73: require a clearly-theirs stretch.
                wins = self._windows(audio, with_app=True)
                # a stretch of our own voice is not the user's (19:33 '메모장, 헤르메스' got in on one)
                wins = [w for w in wins if not (w[2] and w[2] >= w[0] + 0.03)]
                best = max(wins, key=lambda s: s[0], default=(0.0, 1.0, 0.0))
                rescued = best[0] >= CONFIG["speaker_window_sim_busy"] and best[0] >= best[1] + 0.08
            else:
                rescued = self._decide(*best, window=True)
            if rescued:
                log.info("speaker: user found in a 2-s stretch (user %.2f, bg %.2f; whole %.2f/%.2f)",
                         best[0], best[1], su, sb)
                return True, best[0], best[1]
        if not ok and len(audio) >= ENGINE_RATE * 3 and len(self.bg) >= 3 and not strict:
            # The user's words inside a long TV stretch: the whole phrase scores 'TV' (0.66 vs 0.89) and the 2-s rule
            # above misses it, yet 1.5-s windows over the user's words are clearly theirs. 05:31:46 '마인크래프트는
            # 용량이 얼마야' was dropped this way. Two such windows: theirs (trim_to_user then cuts the TV off).
            mine = self._user_windows(audio)
            if mine >= 2:
                log.info("speaker: user found in %d 1.5-s windows inside other sound (whole %.2f/%.2f)", mine, su, sb)
                return True, su, sb
        if not ok and su < CONFIG["speaker_learn_bg_below"]:     # clearly someone else: learn the background
            self.bg = (self.bg + [e])[-self.MAX_BG:]
            self.save()
        return ok, su, sb

    def maybe_user(self, audio: np.ndarray) -> bool:
        """A short phrase with one window that could be the user (close to them and about as close as to the TV):
        worth writing down to see if it is a reply. TV-only phrases score 0.50-0.62 on 'user' here."""
        if not self.active:
            return False
        win = int(1.5 * ENGINE_RATE)
        if len(audio) < win:
            spans = [audio]
        else:
            spans = [audio[i:i + win] for i in range(0, len(audio) - win + 1, ENGINE_RATE // 2)]
        for s in spans:
            try:
                e = self.embed(s)
            except Exception:
                continue
            if e is None:
                continue
            su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
            if su >= CONFIG["speaker_reply_sim"] and su >= sb - 0.03:
                return True
        return False

    def _user_windows(self, audio: np.ndarray) -> int:
        """How many 1.5-s windows are clearly the user's. 'Clearly' = >= 0.66 to the user AND 0.08 over the TV bank:
        with the looser 0.60 / 0.05 a male TV voice scored 4 windows (17:31 '기아 타이거즈…' answered as a request);
        the user's own phrases inside TV score 4-5 such windows, that TV line 0."""
        return len(self._strong_windows(audio))

    def _strong_windows(self, audio: np.ndarray) -> list[int]:
        win, hop, out = int(1.5 * ENGINE_RATE), ENGINE_RATE // 2, []
        for i in range(0, len(audio) - win + 1, hop):
            try:
                e = self.embed(audio[i:i + win])
            except Exception:
                continue
            if e is None:
                continue
            su, sb = self._sim(e, self.ubank), self._sim(e, self.bg)
            if su >= CONFIG["speaker_strong_sim"] and su >= sb + CONFIG["speaker_strong_margin"]:
                out.append(i)
        return out

    def trim_strict(self, audio: np.ndarray) -> np.ndarray | None:
        """Only the stretch around the clearly-user windows (for a phrase the TV kept open for 30 s)."""
        mine = self._strong_windows(audio)
        if not mine:
            return None
        win = int(1.5 * ENGINE_RATE)
        start = max(0, mine[0] - int(0.5 * ENGINE_RATE))
        end = min(len(audio), mine[-1] + win + int(0.9 * ENGINE_RATE))
        return audio[start:end]

    @property
    def active(self) -> bool:
        return bool(CONFIG["speaker_id_enabled"] and self.enrolled and self.PROFILE.exists())

    def user_sim(self, audio: np.ndarray) -> float | None:
        """Similarity of a short stretch (>= 0.8 s) to the enrolled voice; None if it can't be judged."""
        try:
            e = self.embed(audio)
        except Exception:
            log.exception("speaker embed failed")
            return None
        return None if e is None else self._sim(e, self.ubank)

    def trim_to_user(self, audio: np.ndarray) -> np.ndarray:
        """Cut a phrase down to the stretch where the enrolled voice is (TV before/after removed).
        On real recordings user-only 1.5-s windows score 0.66-0.80 and TV-only ones 0.50-0.62
        (e.g. 00:31 '…메모장 틀어봐' = 5.5-8.5 s of a 14 s capture, the rest TV)."""
        if not self.active or len(audio) < 3 * ENGINE_RATE:
            return audio
        win, hop = int(1.5 * ENGINE_RATE), ENGINE_RATE // 2
        sims, pairs = [], []
        for i in range(0, len(audio) - win + 1, hop):
            try:
                e = self.embed(audio[i:i + win])
            except Exception:
                log.exception("speaker embed failed")
                e = None
            su = -1.0 if e is None else self._sim(e, self.ubank)
            sims.append((i, su))
            pairs.append((i, su, -1.0 if e is None else self._sim(e, self.bg)))
        cut = self._trim_by_background(audio, pairs, win)
        if cut is not None:
            return cut
        if not any(s >= CONFIG["speaker_trim_sim"] for _, s in sims):
            return audio                                          # nothing clearly theirs: leave it whole
        # Only cut stretches at the edges that are CLEARLY not the user. Keeping just the >= 0.67 windows lost
        # real words once the TV got louder (00:58 '어제 새벽에' = 2.3 s kept of 9.2 s): with loud TV the user's
        # own windows fall to ~0.6. A few TV words reaching Hermes is far better than dropping the user's.
        keep = [i for i, s in sims if s >= CONFIG["speaker_edge_sim"]]
        pad = int(0.6 * ENGINE_RATE)
        start, end = max(0, keep[0] - pad), min(len(audio), keep[-1] + win + pad)
        if end - start < len(audio) * 0.5 and len(audio) < 12 * ENGINE_RATE:
            return audio                       # would drop most of a normal-length phrase: don't trust it
        if start > 0 or end < len(audio):
            log.info("speaker: kept %.1f-%.1fs of %.1fs (rest is other voices / TV)",
                     start / ENGINE_RATE, end / ENGINE_RATE, len(audio) / ENGINE_RATE)
        return audio[start:end]

    def _trim_by_background(self, audio: np.ndarray, pairs: list[tuple[int, float, float]],
                            win: int) -> np.ndarray | None:
        """Cut the edges that sound more like the learned background (TV) than like the user.
        The user-only rule above missed the TV: TV stretches still score 0.57-0.72 on 'user', but 0.73-0.90 on
        'background', while the user's own stretches score 0.25-0.66 there (04:36 '…브라우저 종료 시켜줘. 오 이 애
        유튜브 하자고.' = user 1.5-7 s, TV after; 04:17 '메모장 열어줘. 아까 이거 얼마?' = user 1.5-4 s).
        None = not enough to go on (no background bank, nothing clearly the user's): use the older rule."""
        if len(self.bg) < 3:
            return None
        mine = [i for i, su, sb in pairs if su >= 0 and su >= sb + CONFIG["speaker_trim_bg_margin"]]
        if not mine:
            return None
        # more room after than before: 0.5 s cut the last syllable ('…알려' heard as '…알고', 05:31)
        start = max(0, mine[0] - int(0.5 * ENGINE_RATE))
        end = min(len(audio), mine[-1] + win + int(0.9 * ENGINE_RATE))
        if end - start < 1.5 * ENGINE_RATE:
            return None
        if start > 0 or end < len(audio):
            log.info("speaker: kept %.1f-%.1fs of %.1fs (edges sound like the TV / background)",
                     start / ENGINE_RATE, end / ENGINE_RATE, len(audio) / ENGINE_RATE)
        return audio[start:end]

    def _decide(self, su: float, sb: float, window: bool = False) -> bool:
        if su >= CONFIG["speaker_accept_sim"]:
            return True
        margin = CONFIG["speaker_margin"] + (CONFIG["speaker_window_extra"] if window else 0.0)   # a 2-s stretch must win clearly
        return su >= CONFIG["speaker_min_sim"] and su >= sb + margin

    def _windows(self, audio: np.ndarray, with_app: bool = False) -> list[tuple]:
        """(user, background[, app]) similarity of 2-s stretches; at most ~12 of them however long the phrase."""
        win = 2 * ENGINE_RATE
        hop = max(ENGINE_RATE, (len(audio) - win) // 11)
        out = []
        for i in range(0, len(audio) - win + 1, hop):
            e = self.embed(audio[i:i + win])
            if e is not None:
                row = (self._sim(e, self.ubank), self._sim(e, self.bg))
                out.append(row + ((self._sim(e, self.app) if len(self.app) >= 2 else 0.0),) if with_app else row)
        return out

    # The app's own voice, heard back through the phone: it scored 0.80-0.81 on the user's bank, as close as the
    # user (0.82-0.85), and our news reading + TV passed as an interruption (19:33). Its own bank: 0.89-0.92.
    MAX_APP = 30

    def app_like(self, e: np.ndarray, su: float) -> bool:
        if len(self.app) < 2:
            return False
        sa = self._sim(e, self.app)
        return sa >= CONFIG["speaker_app_sim"] and sa >= su + CONFIG["speaker_app_margin"]

    def learn_app(self, audio: np.ndarray) -> None:
        """A phrase that turned out to be our own voice (its words match what we just said): learn how we sound."""
        try:
            e = self.embed(audio)
        except Exception:
            return
        if e is None or (self.app and max(float(e @ a) for a in self.app) > 0.98):
            return
        if self.bg and self._sim(e, self.bg) >= 0.85:      # the TV was in it (20:25 sample: 0.94 on the TV bank)
            return
        self.app = (self.app + [e])[-self.MAX_APP:]
        self.save()
        log.info("speaker: learned the app's own voice (%d samples)", len(self.app))

    def enroll(self, audio: np.ndarray) -> bool:
        e = self.embed(audio)
        if e is None:
            return False
        self.user.append(e)
        return True

    def seed_background(self, folder: Path) -> int:
        """After enrolling: recent recordings that clearly are not the user (TV, room noise) seed the
        background bank, so the 'closer to the user than to the background' rule works from the start."""
        n = 0
        for f in sorted(folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)[-150:]:
            if "enroll" in f.name:
                continue
            try:
                with wave.open(str(f)) as w:
                    audio = np.frombuffer(w.readframes(w.getnframes()), np.int16)
                e = self.embed(audio)
            except Exception:
                continue
            # Only phrases clearly unlike the new enrollment: the old, looser limit (0.65 for 'other-voice') let
            # the user's own misjudged phrases into the background, after which the user scored 'background'.
            limit = CONFIG["speaker_min_sim"] - (0.05 if "other-voice" in f.name else 0.15)
            if e is None or self._sim(e, self.user) >= limit:
                continue
            if self.bg and max(float(e @ b) for b in self.bg) > 0.97:   # the same clip saved twice
                continue
            self.bg.append(e)
            n += 1
        self.bg = self.bg[-self.MAX_BG:]
        return n

    def reset(self) -> None:
        self.user, self.bg, self.user_auto = [], [], []
        self.save()

    def save(self) -> None:
        try:
            self.PROFILE.write_text(json.dumps({"user": [e.round(5).tolist() for e in self.user],
                                                "user_auto": [e.round(5).tolist() for e in self.user_auto],
                                                "bg": [e.round(5).tolist() for e in self.bg],
                                                "app": [e.round(5).tolist() for e in self.app]}), encoding="utf-8")
        except OSError:
            log.exception("speaker profile save failed")


ENROLL_LINES = ["안녕 헤르메스, 오늘 날씨 어때?", "근처에 맛있는 돼지국밥집 좀 찾아 줘.", "메모장 열고 할 일 목록 정리해 줘.",
                "지금 컴퓨터 메모리 얼마나 쓰고 있어?", "음악 볼륨 조금만 줄여 줄래?"]
ENROLL_MAX_SEC = 7         # one enrollment sentence takes ~3-5 s; longer means the TV kept the capture open
ENROLL_MIN_MATCH = 0.5     # the transcript must resemble the sentence (not the TV) to become a voice print


def save_utterance(audio: np.ndarray, text: str, tag: str = "") -> None:
    """Keep the last 200 captured utterances (logs/utterances/*.wav) to diagnose clipped words.
    Only the live app saves: test/sim audio here would later be learned as 'background voices'."""
    if not _LIVE:
        return
    d = APP_DIR / "logs" / "utterances"
    try:
        d.mkdir(exist_ok=True)
        name = time.strftime("%H%M%S") + (f"-{tag}" if tag else "") + "-" + re.sub(r"[^\w가-힣]+", "_", text)[:30]
        with wave.open(str(d / f"{name}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(ENGINE_RATE)
            w.writeframes(audio.astype(np.int16).tobytes())
        for old in sorted(d.glob("*.wav"), key=lambda p: p.stat().st_mtime)[:-200]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


class Resampler:
    """Streaming band-limited resampler (Kaiser-windowed sinc, ~64 taps). The old np.interp decimation had no
    low-pass, so everything above 8 kHz in the 44.1/48 kHz mic stream folded back into the speech band as
    noise. Emits exactly `frame` output samples at a time (the engine's 80 ms frames)."""
    HALF = 32                                             # taps on each side, in input samples

    def __init__(self, src_rate: int, dst_rate: int, frame: int) -> None:
        self.step = src_rate / dst_rate
        self.fc = 0.45 / self.step if self.step > 1 else 0.45     # cutoff in cycles per input sample
        self.frame = frame
        self.buf = np.zeros(self.HALF, np.float32)       # history so the first output has its left taps
        self.pos = float(self.HALF - 1)
        self.out = np.zeros(0, np.float32)
        self.taps = np.arange(-self.HALF + 1, self.HALF + 1)

    def _kernel(self, t: np.ndarray) -> np.ndarray:
        w = np.kaiser(2 * self.HALF + 1, 8.0)
        win = np.interp(t, np.arange(-self.HALF, self.HALF + 1), w, left=0.0, right=0.0)
        return 2 * self.fc * np.sinc(2 * self.fc * t) * win

    def process(self, x: np.ndarray) -> list[np.ndarray]:
        self.buf = np.concatenate([self.buf, x.astype(np.float32)])
        last = len(self.buf) - self.HALF - 1
        if last >= self.pos:
            n = int((last - self.pos) // self.step) + 1
            t = self.pos + np.arange(n) * self.step
            base = np.floor(t).astype(np.int64)
            idx = base[:, None] + self.taps[None, :]
            w = self._kernel(idx - t[:, None])
            w /= w.sum(axis=1, keepdims=True)
            self.out = np.concatenate([self.out, (self.buf[idx] * w).sum(axis=1)])
            self.pos += n * self.step
            drop = max(0, int(self.pos) - self.HALF)
            self.buf, self.pos = self.buf[drop:], self.pos - drop
        frames = []
        while len(self.out) >= self.frame:
            frames.append(np.clip(self.out[:self.frame], -32768, 32767).astype(np.int16))
            self.out = self.out[self.frame:]
        return frames


class EchoCanceller:
    """WebRTC AEC3 (via livekit's AudioProcessingModule) on 10 ms / 16 kHz frames.

    Playback feeds the reference ("render") stream; the audio thread pulls one reference frame per captured
    frame (silence when nothing plays), so both streams stay on one thread at a steady real-time pace.
    """
    FRAME = 160                                           # 10 ms at 16 kHz
    HINT_MS = 150                                         # left for AEC3 to track (WebRTC accepts 0..500 ms)

    def __init__(self, delay_ms: int) -> None:
        from livekit import rtc
        self.rtc = rtc
        self.apm = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True,
                                             noise_suppression=bool(CONFIG["aec_noise_suppression"]))
        self.apm.set_stream_delay_ms(self.HINT_MS)
        # Noise suppression helps the level-based detectors (wake word, barge-in, endpointing) but smears
        # consonants and voice timbre, so ASR and speaker ID get a second, echo-cancelled-only copy.
        self.apm_asr = None
        if CONFIG["aec_noise_suppression"]:
            self.apm_asr = rtc.AudioProcessingModule(echo_cancellation=True, high_pass_filter=True,
                                                     noise_suppression=False)
            self.apm_asr.set_stream_delay_ms(self.HINT_MS)
        # The TV -> phone echo arrives ~0.7 s after we write the audio, more than AEC3 aligns well, so the
        # reference itself is held back by the measured delay (in capture-clock time) minus the hint.
        self.lag = max(0.0, delay_ms / 1000 - self.HINT_MS / 1000)
        self.clock = 0.0                                  # advances 10 ms per processed capture sub-frame
        self.next_t = 0.0                                 # keeps consecutive playback chunks contiguous
        self.render: collections.deque = collections.deque(maxlen=1000)   # (due time, 10 ms frame)
        self.silence = np.zeros(self.FRAME, np.int16)

    def set_delay(self, delay_s: float) -> None:
        self.lag = max(0.0, delay_s - self.HINT_MS / 1000)

    def feed_playback(self, pcm_tts_rate: np.ndarray) -> None:
        """Called as each playback chunk is written: resample to 16 kHz and queue 10 ms reference frames."""
        x = pcm_tts_rate.astype(np.float32)
        n = int(len(x) * ENGINE_RATE / TTS_RATE)
        if n < self.FRAME:
            return
        y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.int16)
        t = max(self.clock, self.next_t)
        for i in range(0, n - self.FRAME + 1, self.FRAME):
            self.render.append((t + self.lag, y[i:i + self.FRAME]))
            t += 0.01
        self.next_t = t

    def process(self, frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Clean one captured engine frame (80 ms = 8 x 10 ms): (echo-cancelled + denoised for the detectors,
        echo-cancelled only for ASR / speaker ID; the same array when noise suppression is off)."""
        out = np.empty_like(frame)
        out_asr = np.empty_like(frame) if self.apm_asr is not None else out
        rtc = self.rtc
        for i in range(0, len(frame), self.FRAME):
            self.clock += 0.01
            ref = self.render.popleft()[1] if self.render and self.render[0][0] <= self.clock else self.silence
            sub = frame[i:i + self.FRAME].tobytes()
            for apm, dst in ((self.apm, out), (self.apm_asr, out_asr)):
                if apm is None:
                    continue
                apm.process_reverse_stream(rtc.AudioFrame(ref.tobytes(), ENGINE_RATE, 1, self.FRAME))
                mf = rtc.AudioFrame(sub, ENGINE_RATE, 1, self.FRAME)
                apm.process_stream(mf)
                dst[i:i + self.FRAME] = np.frombuffer(bytes(mf.data), dtype=np.int16)
        return out, out_asr


# ── speech-to-text via hex (the running Hex app transcribes on CPU) ──────────────────────────
def hex_app_running() -> bool:
    if not pc.IS_WIN:                       # Linux: faster-whisper runs in-process
        return True
    return subprocess.run([HEX_CLI, "status"], capture_output=True, timeout=15,
                          creationflags=NO_WINDOW).returncode == 0


def ensure_hex_app() -> bool:
    """Only transcribe through the running app: the standalone CLI path loads the model on the
    GPU (~870 MB) and can starve Strata."""
    if not pc.IS_WIN or hex_app_running():
        return True
    version = (HEX_ROOT / "current-version").read_text(encoding="utf-8").strip()
    subprocess.Popen([HEX_ROOT / "versions" / version / "hex.exe", "app"],
                     creationflags=subprocess.DETACHED_PROCESS | NO_WINDOW,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        time.sleep(1)
        if hex_app_running():
            return True
    return False


def _hex_transcribe(path: str, model: str) -> str:
    """One hex run (one retry on a transient failure, e.g. exit 4 while a dictation is running).
    'No speech was heard' is an answer, not a hiccup: it is not retried (that cost ~2 s per noise).
    Linux: faster-whisper with the same contract (RuntimeError('no speech ...') for silence)."""
    if not pc.IS_WIN:
        return pc.linux_transcribe(path, model, CONFIG)
    for attempt in (1, 2):
        res = subprocess.run([HEX_CLI, "transcribe", "--model", model, "--language", CONFIG["language"], path],
                             capture_output=True, timeout=120, creationflags=NO_WINDOW)
        if res.returncode == 0:
            break
        err = res.stderr.decode("utf-8", "replace").strip()[:300]
        log.warning("hex transcribe (%s) attempt %d failed (%d): %s", model, attempt, res.returncode, err)
        if "no speech" in err:
            break
        time.sleep(0.8)
    if res.returncode != 0:
        raise RuntimeError(f"hex transcribe failed ({res.returncode})")
    try:
        return res.stdout.decode("utf-8").strip()
    except UnicodeDecodeError:          # delegated replies come back in the ANSI code page
        return res.stdout.decode("mbcs", "replace").strip()


# A command that names an app/target but has no action word ('유튜브 다들하고' for '유튜브 닫으라고') is where
# the fast model fails. Only then is the phrase run again through the bigger model (Whisper large-v3-turbo,
# ~7 s on CPU; the GPU is full with Strata), which heard 닫으라고/닫더라고 where Qwen heard 다들하고.
_TARGET_WORD = re.compile(r"(유튜브|메모장|크롬|브라우저|네이버|넷플릭스|스팀|게임|음악|노래|영상|창|탭|프로그램|앱)")
_ACTION_WORD = re.compile(r"(켜|꺼|끄|닫|열|틀|실행|종료|재생|멈|정지|찾|검색|보여|알려|줘|띄워|내려|올려|바꿔|"
                          r"줄여|키워|뭐|어때|있어|없어|\?)")


_SUSPECT = re.compile(r"(다들\s?하고|다들\s?하라고)")    # Qwen's hearing of '닫으라고' (01:26-01:27 log)


def needs_second_pass(text: str) -> bool:
    # only short commands: '음악이랑 Windows 듀얼 부팅...' (a question) got a Whisper pass and took 17.3 s (07:50)
    if not text or len(norm(text)) > 40:
        return False
    if _SUSPECT.search(text):
        return True
    return len(norm(text)) <= 15 and bool(_TARGET_WORD.search(text)) and not _ACTION_WORD.search(text)


def transcribe(audio: np.ndarray, second_pass: bool = True) -> str:
    if not ensure_hex_app():
        raise RuntimeError("hex app unavailable")
    with tempfile.TemporaryDirectory(prefix="hermes-voice-") as tmp:
        path = os.path.join(tmp, "utt.wav")
        with wave.open(path, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(ENGINE_RATE)
            w.writeframes(audio.astype(np.int16).tobytes())
        text = fix_asr(_hex_transcribe(path, CONFIG["asr_model"]))
        second = CONFIG.get("asr_model_second")
        if second and second_pass and needs_second_pass(text) and \
                pc.asr_second_pass_differs(CONFIG["asr_model"], second, CONFIG):
            t = time.time()
            try:
                alt = fix_asr(_hex_transcribe(path, second))
            except RuntimeError:
                alt = ""
            use = bool(alt) and bool(_ACTION_WORD.search(alt)) and not re.search(r"[A-Za-z]{4,}", alt)
            log.info("asr second pass (%.1fs): %r -> %r%s", time.time() - t, text, alt, "" if use else " (kept first)")
            if use:
                text = alt
    return text


# Words the small ASR model keeps mishearing (from logs/utterances). Hex's vocabulary (hex vocabulary list)
# catches some; this catches the rest. Only non-words or forms followed by an open/close verb are touched.
_ASR_FIXES = [
    (re.compile(r"(명후장|매모장|매모창|메모창|외모장|매물장|명\s?모장)"), "메모장"),
    (re.compile(r"매우\s?(짱|장)(?=\s?(을|좀|켜|열|꺼|닫))"), "메모장"),
    (re.compile(r"매우\s?장쾌적"), "메모장 켜줘"),
    (re.compile(r"오빠스|오푸스"), "오퍼스"),
    (re.compile(r"닫더라고"), "닫으라고"),                 # a command to the assistant, not a story
    (re.compile(r"헤르메즈|허르메스"), "헤르메스"),
    (re.compile(r"(?<![가-힣])유폴(?=\s|$|[.,?!]|채널|의|에서)"), "위폴"),   # the user's channel, misheard (03:22, 04:13 logs)
    (re.compile(r"크림\s?(?:데저트|디저트)"), "크림슨 데저트"),   # Crimson Desert, heard as 크림데저트 (05:20)
    (re.compile(r"(?:프로젝트\s?)?(?:존|좀비|촘)\s?보이드"), "프로젝트 좀보이드"),   # heard as '존 보이드' (05:27)
    (re.compile(r"뭐가인지"), "뭐가 있는지"),                          # '게임 뭐가 있는지' heard as '뭐가인지' (05:31)
    # 19:56-19:57 '미증시' heard as '위증시' / '미정시' and briefed as the Korean market (KOSPI)
    (re.compile(r"(?<![가-힣])(위|미|비|이)\s?(증시|정시|쯩시|증세)(?=\s|$|[.,?!]|소식|브리핑|뉴스|어때|좀)"), "미국 증시"),
    (re.compile(r"(?<![가-힣])(응급|은급|음급|운급|윽급|으급|믹|미국)\s?증\s?시(?=\s|$|[.,?!]|소식|브리핑|뉴스|어때|좀)"), "미국 증시"),
    (re.compile(r"미\s?증권"), "미국 증권"),
    (re.compile(r"(?<![가-힣])미장(?=\s|$|[.,?!]|소식|브리핑|어때)"), "미국 증시"),
    (re.compile(r"(티비|TV|tv|텔레비)\s?수리"), r"\1 소리"),            # 'TV 소리를 왜 받아들이냐' heard as 'TV 수리' (04:32)
    # '재미나이 앱켜주' (04:57): the ASR drops the last vowel of 줘 and glues the verb to 앱
    (re.compile(r"(앱|어플)(?=켜|열어|꺼|닫아|틀어|실행)"), r"\1 "),
    (re.compile(r"(켜|열어|틀어|꺼|닫아|해|들어가|보여|찾아|알려|바꿔|띄워|보내|적어|재생해|실행해)\s?주(?=[.?!]|$)"), r"\1 줘"),
]


# On TV noise the model can print the vocabulary itself ('아, 헤르메스, 오퍼스, 스트라타, 큐웬, 유튜브'):
# a comma list of three or more vocabulary terms is never something the user said ('헤르메스, 유튜브 켜줘' is).
_VOCAB = r"(?:메모장|헤르메스|오퍼스|스트라타|큐웬|유튜브)"
_VOCAB_LIST = re.compile(rf"(?:^|(?<=\s))(?:아,?\s*)?{_VOCAB}(?:\s*,\s*{_VOCAB}){{2,}}\s*[.,]?")


def is_vocab_noise(text: str, busy: bool = False) -> bool:
    """Nothing but hint words: two or more is noise; over the app one is too, unless it is a call ('헤르메스')."""
    t = text.strip()
    if not _VOCAB_ONLY.match(t):
        return False
    terms = re.findall(_VOCAB, t)
    return len(terms) >= 2 or (busy and terms != ["헤르메스"])


_KEO = re.compile(r"(?<![가-힣])커(?=\s?(달라고|달라|줘|봐|보라고|줄래|라고))")   # '유튜브 좀 커달라고' = 켜달라고


_LEARNED_FIXES = APP_DIR / "learned" / "asr_fixes.json"
_PENDING_NOTICE = APP_DIR / "learned" / "pending_notice.json"   # self_improve.py NOTICE


def take_pending_notice() -> str:
    """The nightly run's one-time notice (self_improve.notify_if_ready), removed once read."""
    try:
        text = json.loads(_PENDING_NOTICE.read_text(encoding="utf-8")).get("text", "")
        _PENDING_NOTICE.unlink()
    except (OSError, ValueError):
        return ""
    log.info("pending notice: %s", text)
    return text
_learned_cache: dict = {"mtime": None, "rules": []}


def learned_fixes() -> list[tuple[re.Pattern, str]]:
    """Fix rules the nightly self-improvement learned (self_improve.py): 'wrong' matched with any spacing, not
    inside a longer word. Re-read whenever the file changes (and gone again after a rollback)."""
    try:
        mtime = _LEARNED_FIXES.stat().st_mtime
    except OSError:
        _learned_cache.update(mtime=None, rules=[])
        return []
    if mtime != _learned_cache["mtime"]:
        rules = []
        try:
            for r in json.loads(_LEARNED_FIXES.read_text(encoding="utf-8")):
                key = r.get("wrong_key") or ""
                if len(key) >= 2 and r.get("right"):
                    rules.append((re.compile(r"(?<![가-힣])" + r"\s?".join(map(re.escape, key))), r["right"]))
        except (OSError, ValueError, re.error):
            log.exception("learned asr fixes unreadable")
        _learned_cache.update(mtime=mtime, rules=rules)
    return _learned_cache["rules"]


def fix_asr(text: str) -> str:
    fixed = _VOCAB_LIST.sub("", text).strip()
    if _TARGET_WORD.search(fixed):
        fixed = _KEO.sub("켜", fixed)
    for pat, rep in _ASR_FIXES:
        fixed = pat.sub(rep, fixed)
    if len(norm(fixed)) <= 30:          # learned rules: short commands only - '다들하고' is also a real phrase
        for pat, rep in learned_fixes():   # ('모두가 다들하고 있어'), and misheard commands are what hurts
            fixed = pat.sub(rep, fixed)
    if fixed != text:
        log.info("asr fix: %s -> %s", text, fixed)
    return fixed


# ── text-to-speech ───────────────────────────────────────────────────────────────────────────
# Written-style leftovers that must never be read aloud (a voice answer is not a report).
_FILE_EXT = r"(?:py|ps1|psm1|js|ts|json|ya?ml|md|txt|exe|bat|cmd|vbs|log|db|dll|csv|xlsx?|docx?|pptx?|pdf|toml|ini|lnk|sh)"
_MD = [
    (re.compile(r"```.*?```", re.S), " "),                                   # code blocks
    (re.compile(r"`[^`\n]*`"), ""),                                          # inline code: commands, paths
    (re.compile(r"^\s*#{1,6}\s.*$", re.M), ""),                              # headings ('### 기본 정보')
    (re.compile(r"^\s*\|.*\|\s*$", re.M), ""),                               # table rows
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),                           # [text](link) -> text
    (re.compile(r"https?://\S+|www\.\S+"), ""),                              # URLs
    (re.compile(r"[A-Za-z]:[\\/][^\s,)]*|(?<![\w가-힣])(?:~|\.{1,2})?/[\w.\-]+(?:/[\w.\-]+)+"), ""),   # paths
    (re.compile(rf"[\w\-]+\.{_FILE_EXT}\b", re.I), ""),                      # file names (korea_map_helper.py)
    (re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b"), ""),                          # snake_case identifiers
    (re.compile(r"\((?:[^()가-힣]*|[^()]*(?:포트|port)\s*\d+[^()]*)\)"), ""),   # '(pc_helper)', '(포트 8788)'
    (re.compile(r"(?:포트|port)\s*\d{2,5}", re.I), ""),
    (re.compile(r"^\s*(?:[-•*+]|\d+[.)])\s+", re.M), ""),                     # bullets / '1.' list numbers
    (re.compile(r"\*\*([^*]+)\*\*\s*:?"), r"\1,"),                           # '**운영체제**:' -> '운영체제,'
    (re.compile(r"\s*->\s*|\s*→\s*"), "에서 "),
    (re.compile(r"(?<=[가-힣A-Za-z])/(?=[가-힣A-Za-z])"), ", "),             # '생성/편집' -> '생성, 편집'
    (re.compile(r"[*_`#>|]+"), ""),
    (re.compile(r"\(\s*\)|,\s*,"), ","),
]


# Names Hermes keeps writing wrong (it repeats its own earlier replies): fixed before they are spoken or shown.
_NAME_FIXES = [
    (re.compile(r"크림\s?(?:데저트|디저트)"), "크림슨 데저트"),          # Crimson Desert (05:20, 05:24)
    (re.compile(r"프로젝트\s?존\s?보이드|프로젝트\s?좀비\s?보이드"), "프로젝트 좀보이드"),
    (re.compile(r"(?<![가-힣])유폴(?=\s|$|[.,?!]|채널|의|에서)"), "위폴"),
    # CPU names: 'i7-14700' was read '아이칠-만 사천칠백'
    (re.compile(r"(?<![A-Za-z])[iI]3[-\s]?(?=\d)"), "아이쓰리 "), (re.compile(r"(?<![A-Za-z])[iI]5[-\s]?(?=\d)"), "아이파이브 "),
    (re.compile(r"(?<![A-Za-z])[iI]7[-\s]?(?=\d)"), "아이세븐 "), (re.compile(r"(?<![A-Za-z])[iI]9[-\s]?(?=\d)"), "아이나인 "),
]


# Sizes and percentages are read with Sino-Korean numbers: Hermes wrote '아홉 기가반' for 9.5GB (05:27), which is
# heard as wrong. Native numerals right before these units are switched ('아홉 기가반' -> '구 점 오 기가').
_NATIVE_TO_SINO = {"한": "일", "하나": "일", "두": "이", "둘": "이", "세": "삼", "셋": "삼", "네": "사", "넷": "사",
                   "다섯": "오", "여섯": "육", "일곱": "칠", "여덟": "팔", "아홉": "구"}
_NATIVE_NUM = "|".join(sorted(_NATIVE_TO_SINO, key=len, reverse=True))
_NATIVE_BEFORE_UNIT = re.compile(rf"(?<![가-힣])(열\s?(?:{_NATIVE_NUM})?|{_NATIVE_NUM})\s?(?=(?:기가|메가|테라|킬로바이트|퍼센트))")


def _sino_unit(m: re.Match) -> str:
    w = m.group(1).replace(" ", "")
    if w.startswith("열"):
        rest = w[1:]
        return "십" + (_NATIVE_TO_SINO.get(rest, "") if rest else "") + " "
    return _NATIVE_TO_SINO[w] + " "


_TOOL_MARKUP = re.compile(r"<\s*/?\s*(?:function|parameter|tool_call|tool_use|invoke)\b", re.I)


def cut_tool_markup(text: str) -> str:
    """A tool call the model wrote as text ('… 보겠습니다. < <function= <parameter= </parameter') is never read:
    everything from the first tag on is dropped (18:05 it was read aloud)."""
    m = _TOOL_MARKUP.search(text or "")
    return (text[:m.start()].rstrip(" <") if m else text) if text else text


def fix_names(text: str) -> str:
    text = cut_tool_markup(text)
    for pattern, repl in _NAME_FIXES:
        text = pattern.sub(repl, text)
    # the local Qwen sometimes slips Chinese into Korean ('…알려주시면升级 가능 여부', 17:49)
    text = text.replace("升级", "업그레이드 ").replace("确认", "확인").replace("推荐", "추천")
    text = re.sub(r"(?<![(（])[一-鿿]{1,6}(?![^(（]*[)）])", "", text)   # Hanzi left outside parentheses
    text = _NATIVE_BEFORE_UNIT.sub(_sino_unit, text)
    text = re.sub(r"(?<=[일이삼사오육칠팔구십])\s?(기가|메가|테라)반", r" 점 오 \1", text)     # '구 기가반' -> '구 점 오 기가'
    return text


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def spoken_limit() -> int:
    """Sentences spoken before stopping with the 'more' prompt; 0 in config = no limit."""
    return CONFIG.get("max_spoken_sentences") or 10 ** 9


def cut_heard(sentence: str, frac: float) -> tuple[str, str]:
    """Split a sentence at the point the user had heard when they cut in (frac of its audio), on a word boundary:
    (heard, not heard). Korean TTS time is close enough to proportional to the characters for this."""
    k = int(len(sentence) * max(0.0, min(1.0, frac)))
    if k <= 0:
        return "", sentence
    if k >= len(sentence):
        return sentence, ""
    sp = sentence.rfind(" ", 0, k + 1)
    if sp <= 0:                                   # not even the first word was finished
        return "", sentence
    return sentence[:sp].rstrip(" ,"), sentence[sp:].lstrip()


def speakable(text: str) -> str:
    text = fix_names(text)
    # the local 9B sometimes slips a Chinese character into Korean ('잘動하고'): the voice would read it as noise
    text = _CJK.sub("", text)
    for pattern, repl in _MD:
        text = pattern.sub(repl, text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r"^[,.:\s]+|[,:\s]+$", "", text)
    return text if re.search(r"[가-힣A-Za-z0-9]", text) else ""


# Named voices the user can pick by speaking ("유나 목소리로 바꿔줘"): name -> (engine, voice id)
VOICES = {
    "서연": ("supertonic", "F1"), "지민": ("supertonic", "F2"), "하은": ("supertonic", "F3"),
    "유나": ("supertonic", "F4"), "수아": ("supertonic", "F5"),
    "민준": ("supertonic", "M1"), "도윤": ("supertonic", "M2"), "서준": ("supertonic", "M3"),
    "하준": ("supertonic", "M4"), "지호": ("supertonic", "M5"),
    "선희": ("edge", "ko-KR-SunHiNeural"), "인준": ("edge", "ko-KR-InJoonNeural"),
}
VOICE_GENDER = {n: "female" for n in ("서연", "지민", "하은", "유나", "수아", "선희")} | \
               {n: "male" for n in ("민준", "도윤", "서준", "하준", "지호", "인준")}

_supertonic: dict = {"styles": {}}


def _supertonic_engine(voice_id: str | None = None):
    """Load Supertonic once (ONNX on CPU; a few threads so Strata's CPU experts keep theirs)."""
    if "tts" not in _supertonic:
        os.environ.setdefault("SUPERTONIC_INTRA_OP_THREADS", "4")
        from supertonic import TTS
        t = time.time()
        _supertonic["tts"] = TTS(auto_download=True)
        log.info("supertonic loaded in %.1fs (%d Hz)", time.time() - t, _supertonic["tts"].sample_rate)
    voice_id = voice_id or CONFIG["supertonic_voice"]
    if voice_id not in _supertonic["styles"]:
        _supertonic["styles"][voice_id] = _supertonic["tts"].get_voice_style(voice_name=voice_id)
    return _supertonic["tts"], _supertonic["styles"][voice_id]


def current_voice() -> tuple[str, str]:
    return (CONFIG["tts_engine"],
            CONFIG["supertonic_voice"] if CONFIG["tts_engine"] == "supertonic" else CONFIG["tts_voice"])


def voice_name(engine: str, voice_id: str) -> str:
    return next((n for n, v in VOICES.items() if v == (engine, voice_id)), voice_id)


def has_batchim(word: str) -> bool:
    ch = word[-1]
    return "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0


def synthesize(text: str, voice: tuple[str, str] | None = None) -> np.ndarray:
    engine, voice_id = voice or current_voice()
    if engine == "supertonic":
        try:
            tts, style = _supertonic_engine(voice_id)
            spoken = ko_normalize.normalize(text)          # 18GB -> 십팔 기가바이트, CPU -> 씨피유
            if spoken != text:
                log.info("tts normalize: %s -> %s", text, spoken)
            wav, _ = tts.synthesize(spoken, voice_style=style, lang=CONFIG["language"],
                                    total_steps=CONFIG["supertonic_steps"],
                                    speed=CONFIG["supertonic_speed"])
            pcm = np.clip(np.asarray(wav, dtype=np.float32).reshape(-1), -1, 1)
            peak = float(np.abs(pcm).max()) if pcm.size else 0.0
            if peak > 0.02:                                   # output peaks ~0.3: normalize to 0.85
                pcm = pcm * (0.85 / peak)
            if tts.sample_rate != TTS_RATE:
                n = int(len(pcm) * TTS_RATE / tts.sample_rate)
                pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm)
            return (pcm * 32767).astype(np.int16)
        except Exception:
            log.exception("supertonic failed; falling back to edge for this sentence")
    return _edge_synthesize(text, voice_id if engine == "edge" else CONFIG["tts_voice"])


def _edge_synthesize(text: str, edge_voice: str) -> np.ndarray:
    async def _mp3() -> bytes:
        chunks = []
        async for chunk in edge_tts.Communicate(text, edge_voice).stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        return b"".join(chunks)
    mp3 = asyncio.run(_mp3())
    pcm = subprocess.run([FFMPEG, "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1",
                          "-ar", str(TTS_RATE), "pipe:1"], input=mp3, capture_output=True,
                         check=True, creationflags=NO_WINDOW).stdout
    return np.frombuffer(pcm, dtype=np.int16)


_speech_cache: dict[str, np.ndarray] = {}

# (pattern on tool name + preview label, line) — said once per turn when Hermes starts such a tool
TOOL_FILLERS = [
    (r"korea_map_helper|maps?\b|geocode", "지도에서 찾아볼게요."),
    (r"escalate\.py.*\bstart\b", "상위 모델에게 넘길게요."),
    (r"escalate\.py.*\b(wait|reply)\b", "상위 모델이 작업 중이에요. 조금만 기다려 주세요."),
    (r"pc_helper|sysinfo|topmem", "컴퓨터 상태를 확인해 볼게요."),
    (r"wepoll_notebooklm", "노트북엘엠 작업을 하고 있어요."),
    (r"us_market_briefing|stocks?\b", "시장 정보를 모으고 있어요."),
    (r"^web_search|^web_extract|search", "인터넷에서 찾아볼게요."),
    (r"^browser", "브라우저로 확인해 볼게요."),
    (r"^(write_file|patch)", "파일을 고치는 중이에요."),
    (r"^(read_file|search_files)", "파일을 살펴볼게요."),
    (r"^vision", "화면을 살펴보고 있어요."),
    (r"^delegate_task", "작업을 나눠서 처리하고 있어요."),
    (r"^(terminal|process|execute_code)", "컴퓨터에서 확인해 볼게요."),
]   # skill_view, memory, todo … are internal: no line


def tool_filler(event: dict) -> str | None:
    probe = f"{event.get('tool', '')} {event.get('label', '')}"
    return next((line for pattern, line in TOOL_FILLERS if re.search(pattern, probe, re.I)), None)


def fixed_lines() -> list[str]:
    return [*CONFIG["greetings"], CONFIG["no_speech_prompt"], CONFIG["not_understood_prompt"],
            *CONFIG["fillers_first"], *CONFIG["fillers_more"], *CONFIG["fillers_long"],
            *(line for _p, line in TOOL_FILLERS)]


def cached_speech(text: str) -> np.ndarray:
    """Fixed prompts (greetings, fillers, …) are synthesized once and reused."""
    if text not in fixed_lines():
        return synthesize(text)
    if text not in _speech_cache:
        _speech_cache[text] = synthesize(text)
    return _speech_cache[text]


def warm_prompts() -> None:
    for text in fixed_lines():
        try:
            cached_speech(text)
        except Exception:
            log.exception("prompt warm-up failed")


def tone(freq: float, ms: int, vol: float = 0.25) -> np.ndarray:
    t = np.arange(int(TTS_RATE * ms / 1000)) / TTS_RATE
    env = np.minimum(1, np.minimum(t, t[::-1]) * 60)          # 16 ms fade in/out
    return (np.sin(2 * np.pi * freq * t) * env * vol * 32767).astype(np.int16)


BEEP_START = np.concatenate([tone(660, 90), tone(880, 110)])
BEEP_END = np.concatenate([tone(880, 90), tone(560, 130)])
CHIME = np.concatenate([tone(988, 120), tone(0.0001, 60, 0.0), tone(1319, 160), tone(0.0001, 60, 0.0), tone(988, 120),
                        tone(1319, 220)])                     # reminders / alarms


# ── sentence splitting for streamed replies ──────────────────────────────────────────────────
# A sentence ends at . ! ? … ~ followed by real whitespace (or a newline). While streaming, punctuation at
# the very end of the buffer is NOT an end yet ("평점 4." may continue as "4.5점"), and a dot between digits
# never is.
# A newline always ends a sentence too (list items and headings rarely end with a period).
_SENT_END = re.compile(r"(.+?(?:(?:(?<!\d)[.!?。…~]+|\d[!?。…~]+)(?=\s)|\n))", re.S)
_SENT_END_FINAL = re.compile(r"(.+?(?:(?:(?<!\d)[.!?。…~]+|\d[!?。…~]+)(?=\s|$)|\n))", re.S)


def pop_sentences(buf: str, final: bool = False) -> tuple[list[str], str]:
    out, pos = [], 0
    for m in (_SENT_END_FINAL if final else _SENT_END).finditer(buf):
        out.append(m.group(1))
        pos = m.end()
    rest = buf[pos:]
    if len(rest) > 140:                                        # long clause without punctuation
        cut = max(rest.rfind(",", 0, 140), rest.rfind(" ", 0, 140))
        if cut > 40:
            out.append(rest[:cut + 1])
            rest = rest[cut + 1:]
    if final and rest.strip():
        out.append(rest)
        rest = ""
    return [s for s in (speakable(x) for x in out) if s], rest


# ── the assistant ────────────────────────────────────────────────────────────────────────────
class HermesVoice:
    def __init__(self) -> None:
        self.state = IDLE
        self.ui_q: queue.Queue = queue.Queue()
        self.audio_q: queue.Queue = queue.Queue(maxsize=200)
        self.interrupt = threading.Event()
        self.session_thread: threading.Thread | None = None
        self.capture: dict | None = None          # active listen_once() request
        self.noise_floor = 120.0
        self.vad = SileroVAD() if CONFIG.get("vad_enabled", True) else None
        self.vad_p = 1.0
        self.http_resp = None
        self.key = api_key()
        self.features = OpenWakeWordFeatures.from_builtin()
        # Hermes ships hey_hermes.tflite; without it (Hermes installed elsewhere, set 'wake_model') only the hotkey,
        # Enter (headless) or `--toggle` start a conversation
        self.wake = OpenWakeWord.from_model(str(WAKE_MODEL)) if WAKE_MODEL.exists() else None
        if self.wake is None:
            log.warning("wake word model not found (%s): wake word off, use the hotkey / --toggle", WAKE_MODEL)
        self.wake_streak = 0
        self.lock = threading.Lock()
        self.play_lock = threading.Lock()
        self.last_play_end = 0.0
        self.awaiting_voice = False     # after a voice tour, a bare name ("유나") picks that voice
        self.awaiting_model = False     # after the model list, a bare name ("오퍼스") picks that model
        self.last_volume_at = 0.0       # recent volume command -> numeric follow-ups count as volume
        self.turn_note = ""             # one-shot note appended to the next Hermes message
        self.last_answer = ""           # Hermes' previous answer: '계속해' continues from it instead of restarting
        self.last_request = ""          # the user's previous request (carried into a fresh conversation)
        # step-up (Haiku -> Sonnet -> Opus): which model this turn uses, and what the last answer needed
        self.model_override: dict | None = None
        self.rung_system = ""           # the current rung's fixed rules: sent as a system message, never stored
        self.can_step_up = False
        self.step_up_requested = False
        self.turn_failed = False
        self.last_tier = 0
        # media keys, timers/alarms/reminders, voice notes: answered by the app itself (extras.py)
        self.extras = extras.Extras(self, log)
        self.session_turns = 0          # turns in the current Hermes conversation (capped: conversation_max_turns)
        self.last_reject_t = 0.0        # when a phrase was last ignored as 'not the user'
        self.auto_escalate = False      # an error happened and an escalation preset exists
        self.more: list[str] = []       # rest of a long answer, read on '계속'
        self.promised_only = False      # last answer announced an action ('켜드릴게요') but ran no tool
        self.degenerate = False         # Hermes answered with a lone '네'/'메': retry in a fresh conversation
        self.stalled = False            # Hermes sent nothing for turn_stall_sec: retry in a fresh conversation
        self.keep_rule_line = False     # this request's chat line came from a '아니/말고' fix: keep it
        self.awaiting_approval = False  # '실행할까요?' asked: an answer buried in TV sound is read by its words
        self.wake_checking = False      # a 'Hey Hermes' is being checked against the user's voice
        self.last_wake_reject = 0.0     # when a wake was ignored as the TV (a second call soon after always starts)
        self.last_channel = ""          # last YouTube channel opened ('여기서 최신 동영상 틀어줘' means this one)
        self.jobs: list[Job] = []       # Hermes requests in flight (foreground and background), newest last
        self.job_q: queue.Queue = queue.Queue()   # background job finished / needs approval -> the session loop
        self.detach_request = False     # the user started a new request while we were thinking: background it
        self.detached = False           # the last run_turn handed its request to the background
        self.side_session: str | None = None      # foreground conversation while the main one is busy
        self.recent: collections.deque = collections.deque(maxlen=4)   # (request, answer): carried into a new
                                                                         # conversation when we roll over
        self.end_after_turn = False     # a game started (Strata stopped): close the conversation after this turn
        self.speaker = SpeakerID()      # '내 목소리 등록해줘' -> only the enrolled voice is listened to
        self.enrolling = False
        # barge-in: hear the user while we speak/think, telling them apart from our own echo
        self.ring: list[np.ndarray] = []         # last ~6 s of mic frames (pre-roll for interruptions)
        self.ring_meta: list[tuple[float, float]] = []   # (time, detector rms) of each ring frame
        self.consumed_until = 0.0                # mic audio up to this time was already captured and handled
        self.played: list[tuple[float, float]] = []   # (time, rms) of what we sent to the speaker
        self.echo_gain = min(MAX_ECHO_GAIN, float(CONFIG.get("echo_gain", 0.15)))   # learned echo level
        self.echo_delay = CONFIG.get("echo_delay")    # measured TV -> phone mic delay (s), None = unknown
        self.mic_env = collections.deque(maxlen=400)  # (time, rms) of the last ~32 s of mic frames
        self.aec: EchoCanceller | None = None
        if CONFIG["aec_enabled"]:
            try:
                self.aec = EchoCanceller(int((self.echo_delay or 0.3) * 1000))
                # with AEC the mic only carries a small residual of our voice: its own (much lower) level
                self.echo_gain = min(MAX_ECHO_GAIN, float(CONFIG.get("echo_gain_aec", 0.05)))
                log.info("echo cancellation on (WebRTC AEC3, stream delay %d ms)", int((self.echo_delay or 0.3) * 1000))
            except Exception:
                log.exception("echo cancellation unavailable; using echo estimate only")
        self.barge_ok = False            # True while a Hermes turn / prompt is playing or thinking
        self.barge_streak = 0
        self.last_spoken = ""            # what we said most recently (echo check on barge-in text)
        # soft barge-in: duck/pause our voice while judging what the user said over it
        self.duck = 1.0                  # playback gain while a barge-in is being judged
        self.hold = threading.Event()    # set -> playback pauses mid-sentence (resumes on clear)
        self.barge_judging = False       # a barge-in capture / transcription / decision is in progress
        # separate input channel (duplex_input): phrase being recorded -> analysis queue -> user texts
        self.seg: dict | None = None
        self.seg_q: queue.Queue = queue.Queue()
        self.text_q: queue.Queue = queue.Queue()
        self.worker_busy = False
        threading.Thread(target=self.input_worker, daemon=True, name="input").start()
        self.barge_text: str | None = None   # judged as a real interruption: the user's next message
        self.barge_note = ""             # context for Hermes about where it was cut off
        self.turn_ctx: dict | None = None    # current Hermes turn: request + sentences actually spoken

    # ── plumbing ──
    def set_state(self, state: str, text: str | None = None) -> None:
        self.state = state
        self.ui_q.put(("state", state, text))

    def show(self, who: str, text: str) -> None:
        self.ui_q.put(("line", who, text))

    def heard_so_far(self, ctx: dict) -> tuple[str, str]:
        """(what the user has heard of this answer, the not-yet-heard rest of the sentence playing now). The
        sentence being played (or paused while the user talks) counts only up to where playback had got to."""
        said = list(ctx.get("said") or [])
        rest = ctx.get("unheard", "")
        if said and self.play_lock.locked() and not rest:   # mid-sentence right now
            heard, rest = cut_heard(said[-1], getattr(self, "play_frac", 1.0))
            said[-1:] = [heard] if heard else []
        return " ".join(said)[-300:], rest

    def play(self, pcm: np.ndarray) -> bool:
        """Blocking playback at the assistant's own volume (system volume untouched); stops on interrupt."""
        pcm = apply_volume(pcm, CONFIG["tts_volume"])
        step = TTS_RATE // 10
        try:
            with self.play_lock, sd.OutputStream(samplerate=TTS_RATE, channels=1, dtype="int16") as out:
                self.play_frac = 1.0
                lag = int(CONFIG.get("heard_lag_sec", 0.3) * TTS_RATE)
                for i in range(0, len(pcm), step):
                    if self.hold.is_set() or self.interrupt.is_set():   # where the user stopped listening
                        self.play_frac = max(0, i - lag) / max(1, len(pcm))
                    while self.hold.is_set() and not self.interrupt.is_set():
                        time.sleep(0.02)                     # paused while the user talks over us
                    if self.interrupt.is_set():
                        return False
                    chunk = pcm[i:i + step]
                    if self.duck < 1.0:
                        chunk = (chunk.astype(np.float32) * self.duck).astype(np.int16)
                    out.write(chunk)
                    if self.aec is not None:
                        self.aec.feed_playback(chunk)        # reference for echo cancellation
                    # remember what went to the speaker: the echo estimate for barge-in
                    self.played.append((time.time(), float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))))
            return True
        finally:
            self.last_play_end = time.time()

    def echo_estimate(self) -> tuple[float, float]:
        """(expected echo rms at the mic now, playback rms it comes from). With a measured echo delay the
        estimate follows our speech envelope shifted by that delay (so it drops right after we stop and
        between words); before that is known, the loudest playback within 1.6 s is assumed."""
        now = time.time()
        self.played = [p for p in self.played if now - p[0] < 30.0]
        if self.echo_delay is not None:
            lo, hi = now - self.echo_delay - 0.25, now - self.echo_delay + 0.15
        else:
            lo, hi = now - 1.6, now
        recent = [r for t, r in self.played if lo <= t <= hi]
        ref = max(recent) if recent else 0.0
        return self.echo_gain * ref, ref

    def measure_echo_path(self) -> None:
        """Cross-correlate what we played with what the mic heard over the last 30 s to find the TV ->
        phone delay and level. Called after each turn; needs enough playback to be meaningful."""
        played = [p for p in self.played if p[1] > 0]
        mic = list(self.mic_env)
        if len(played) < 40 or len(mic) < 100:
            return
        t_start, t_end = played[0][0], played[-1][0] + 1.5
        grid = np.arange(t_start, t_end, 0.04)
        pt, pr = np.array([p[0] for p in played]), np.array([p[1] for p in played])
        mt, mr = np.array([m[0] for m in mic]), np.array([m[1] for m in mic])
        ref_at = lambda t: np.where(np.abs(pt[np.clip(np.searchsorted(pt, t) - 1, 0, len(pt) - 1)] - t) < 0.15,
                                    pr[np.clip(np.searchsorted(pt, t) - 1, 0, len(pt) - 1)], 0.0)
        mic_g = np.interp(grid, mt, mr)
        best = (0.0, None)
        for d in np.arange(0.0, 1.6, 0.04):
            ref_g = ref_at(grid - d)
            mask = ref_g > 0
            if mask.sum() < 40:
                continue
            c = np.corrcoef(ref_g[mask], mic_g[mask])[0, 1]
            if np.isfinite(c) and c > best[0]:
                best = (c, d)
        corr, delay = best
        if delay is None or corr < 0.35:
            if self.aec is not None:                 # AEC removed it: barely any echo left to guard against
                self.echo_gain = max(0.02, self.echo_gain * 0.7)
            log.info("echo path: no clear echo (best corr %.2f), gain %.3f", corr, self.echo_gain)
            return
        ref_g = ref_at(grid - delay)
        mask = ref_g > 800
        if mask.sum() >= 20:
            ratios = mic_g[mask] / ref_g[mask]
            self.echo_gain = float(np.clip(np.percentile(ratios, 60), 0.01, MAX_ECHO_GAIN))
        self.echo_delay = float(delay)
        if self.aec is not None:
            self.aec.set_delay(self.echo_delay)
        log.info("echo path: delay %.2f s, gain %.3f (corr %.2f)", self.echo_delay, self.echo_gain, corr)

    def learn_echo(self, rms: float, ref: float) -> None:
        """Track how loud our own playback comes back (quick to rise, slow to fall)."""
        if ref < 800 or rms < self.noise_floor * 1.2:
            return
        ratio = min(rms / ref, MAX_ECHO_GAIN)
        # slow both ways and capped: the user's quieter words during playback must not inflate the
        # estimate (a high gain makes every reply look like echo and nothing gets heard)
        rate = 0.05 if ratio > self.echo_gain else 0.03
        self.echo_gain = min(MAX_ECHO_GAIN, max(0.01, self.echo_gain + rate * (ratio - self.echo_gain)))

    # ── audio input thread: one stream, routed by state ──
    def audio_callback(self, indata, frames, time_info, status) -> None:
        try:
            self.audio_q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def audio_loop(self) -> None:
        # Started at login the sound server may not be up yet ("host API not found"): retry instead of
        # losing the mic for the whole session. PortAudio is re-initialized so it sees the new devices.
        delay = 1.0
        while True:
            try:
                return self._audio_stream()
            except sd.PortAudioError as e:
                log.warning("mic open failed (%s); retrying in %.0f s", e, delay)
                time.sleep(delay)
                delay = min(delay * 2, 10.0)
                try:
                    sd._terminate()
                    sd._initialize()
                except Exception:  # noqa: BLE001
                    pass

    def _audio_stream(self) -> None:
        dev = sd.query_devices(kind="input")
        rate = int(dev["default_samplerate"])
        block = round(FRAME * rate / ENGINE_RATE)
        log.info("mic: %s @ %d Hz", dev["name"], rate)
        resampler = Resampler(rate, ENGINE_RATE, FRAME)
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block,
                            callback=self.audio_callback):
            while True:
                raw = self.audio_q.get()
                for frame in resampler.process(raw):
                    asr = frame
                    if self.aec is not None:
                        try:
                            frame, asr = self.aec.process(frame)   # our own voice removed from the mic
                        except Exception:
                            log.exception("AEC failed; continuing without it")
                            self.aec = None
                    self.on_frame(frame, asr)

    def on_frame(self, frame: np.ndarray, asr: np.ndarray | None = None) -> None:
        """frame: denoised (levels, wake word); asr: what gets recorded for ASR / speaker ID."""
        asr = frame if asr is None else asr
        rms = float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))
        vad = self.vad
        self.vad_p = vad.feed(asr) if vad is not None and vad.ok and CONFIG.get("vad_enabled", True) else 1.0
        now = time.time()
        # ~6 s of history = pre-roll for interruptions and for replies that began before listening did
        self.ring, self.ring_meta = (self.ring + [asr])[-RING_FRAMES:], (self.ring_meta + [(now, rms)])[-RING_FRAMES:]
        self.mic_env.append((now, rms))               # envelope history for echo-path measurement
        cap = self.capture
        if cap is not None:                           # enrollment (or the legacy path) records on its own
            self.seg = None
            self.feed_capture(cap, asr, rms)
            return
        if self.state != IDLE:
            if CONFIG["duplex_input"]:
                if not self.enrolling:
                    self.feed_input(asr, rms)         # the user's own channel, whatever we are doing
            elif CONFIG["voice_barge"] and self.barge_ok and not self.barge_judging and not self.enrolling:
                self.check_barge(rms)                 # the user may talk over us
            return
        self.seg = None
        self.noise_floor = 0.98 * self.noise_floor + 0.02 * min(rms, 3 * self.noise_floor + 50)
        # The wake model gets the echo-cancelled audio WITHOUT noise suppression: WebRTC NS took a clear
        # 'Hey Hermes' from 0.95 down to 0.26, so it almost never fired ('10번은 불러야 반응').
        over, peak = False, 0.0
        for emb in (self.features.process_streaming(asr.tobytes()) if self.wake is not None else ()):
            for score in self.wake.process_streaming(emb):
                over |= score >= CONFIG["wake_threshold"]
                peak = max(peak, float(score))
        self.wake_streak = self.wake_streak + 1 if over else 0
        self.wake_peak = max(getattr(self, "wake_peak", 0.0), peak)
        if self.wake_streak >= CONFIG["wake_confirm_frames"]:
            peak_now = self.wake_peak
            self.wake_streak, self.wake_peak = 0, 0.0
            if self.session_thread and self.session_thread.is_alive() or self.wake_checking:
                return                                    # already starting / talking
            log.info("wake word detected (peak %.2f)", peak_now)
            self.wake_checking = True
            clip = np.concatenate(self.ring[-20:]) if self.ring else None       # the last ~1.6 s
            threading.Thread(target=self.verify_wake, args=(clip,), daemon=True).start()
        elif peak < 0.1 and self.wake_peak >= 0.3:          # a call that didn't quite make it: log for tuning
            log.info("wake word near miss (peak %.2f, threshold %.2f)", self.wake_peak, CONFIG["wake_threshold"])
            self.wake_peak = 0.0

    def verify_wake(self, clip: np.ndarray | None) -> None:
        """'Hey Hermes' heard: is it the user, or the TV? 19:16-19:38 the TV woke us 9 times in 22 minutes (every
        phrase afterwards scored user 0.45-0.50 vs TV 0.98). A wake that sounds clearly like the TV is ignored;
        calling twice within wake_retry_sec always starts (so a real call is never locked out), as does F8."""
        try:
            start = True
            if clip is not None and self.speaker.active and len(clip) >= int(0.8 * ENGINE_RATE):
                e = self.speaker.embed(clip.astype(np.float32))
                if e is not None:
                    su, sb = self.speaker._sim(e, self.speaker.ubank), self.speaker._sim(e, self.speaker.bg)
                    tv = sb >= su + CONFIG["wake_tv_margin"]
                    retry = time.time() - self.last_wake_reject < CONFIG["wake_retry_sec"]
                    log.info("wake check: user %.2f, background %.2f -> %s", su, sb,
                             "TV (ignored)" if tv and not retry else ("called again: start" if tv else "user"))
                    save_utterance(clip, "", "wake-tv" if tv else "wake-user")
                    if tv and not retry:
                        self.last_wake_reject = time.time()
                        start = False
            if start:
                self.start_session()
        except Exception:
            log.exception("wake check failed - starting anyway")
            self.start_session()
        finally:
            self.wake_checking = False

    def check_barge(self, rms: float) -> None:
        """While Hermes speaks or thinks: start a capture as soon as the user clearly talks over the echo."""
        echo, ref = self.echo_estimate()
        threshold = max(CONFIG["min_speech_rms"] * 1.2, self.noise_floor * CONFIG["speech_over_noise"],
                        echo * CONFIG["barge_echo_margin"])
        if rms < threshold:
            # leaky count: the dip between two syllables ("그만-해") must not reset it
            self.barge_streak = max(0, self.barge_streak - 1) if rms >= threshold * 0.5 else 0
            self.learn_echo(rms, ref)
            return
        self.barge_streak += 1
        if self.barge_streak < CONFIG["barge_frames"]:
            return
        sec = FRAME / ENGINE_RATE
        pre = list(self.ring[-(self.barge_streak + 8):])           # the words so far + ~0.6 s before
        cap = {"started": True, "pre": [], "frames": pre, "t0": time.time(), "timeout": 0, "waited": 0.0,
               "silence": 0.0, "voiced": self.barge_streak * sec, "done": threading.Event(), "result": None,
               "barge": True, "start_t": time.time(),
               "during": "speaking" if self.play_lock.locked() else "thinking"}
        log.info("barge-in: user speech over %s (rms %.0f, echo est %.0f, gain %.3f)", cap["during"], rms, echo,
                 self.echo_gain)
        self.barge_streak = 0
        self.barge_judging = True
        self.capture = cap
        self.watch_speaker(cap)
        self.ui_q.put(("state", LISTENING, "🎤 듣는 중…"))
        if CONFIG["smart_barge"]:
            self.duck = CONFIG["barge_duck"]                        # keep talking softly while we listen
        else:
            self.barge_in()                                         # old behaviour: stop at once
        threading.Thread(target=self.judge_barge, args=(cap,), daemon=True).start()

    def judge_barge(self, cap: dict) -> None:
        """Transcribe what the user said over us and decide: keep talking, stop, or stop and answer it."""
        decision, text = "ignore", ""
        try:
            cap["done"].wait(CONFIG["max_utterance_sec"] + 3)
            self.capture = None
            audio = cap["result"]
            if audio is not None:
                # judged audio is used up; a dropped (too short) capture stays in the ring for the next listen
                self.consumed_until = time.time()
                ok, su, sb = self.speaker.check(audio)
                if not ok:
                    log.info("barge-in: not the user's voice (user %.2f, background %.2f) - ignored", su, sb)
                    save_utterance(audio, "", "barge-other-voice")
                    audio = None
                else:
                    audio = self.speaker.trim_to_user(audio)
            if audio is not None:
                t = time.time()
                text = transcribe(audio)
                log.info("ASR %.1fs (%.1fs audio) [barge-in]: %s", time.time() - t, len(audio) / ENGINE_RATE, text)
                save_utterance(audio, text, "barge")
                if cap.get("too_long") and len(norm(text)) > 60:
                    log.warning("barge-in: runaway capture (%d chars) - ignored", len(norm(text)))
                    text = ""
                elif text and same_as_spoken(text, self.last_spoken):
                    log.info("barge-in was our own echo: %s", text)
                    text = ""
                elif text:
                    stripped = strip_echo(text, self.last_spoken)
                    if stripped != text:
                        log.info("stripped echo prefix: %s -> %s", text, stripped)
                    text = stripped if norm(stripped) else ""
            decision = barge_intent(text)
            still_talking = self.barge_ok            # False once the turn ended while the user was speaking
            if not still_talking and decision != "ignore":
                decision = "interrupt"               # we already finished: whatever they said is the reply
            if not CONFIG["smart_barge"] and decision != "ignore":
                decision = "interrupt"
            log.info("barge-in judged: %s (%s) | %s", decision, cap["during"], text)
            if decision == "interrupt":
                ctx = self.turn_ctx
                if ctx and still_talking:
                    said, unheard = self.heard_so_far(ctx)
                    self.barge_note = (
                        f"[음성 앱 메모: 사용자가 직전 요청 '{ctx['request'][:200]}'에 대한 답을 "
                        + (f"듣다가 '{said}'까지 들은 시점에 끼어들었다. " if said else "기다리던 중(아직 답 전) 끼어들었다. ")
                + (f"그 문장의 뒷부분 '{unheard[:120]}'은 못 들었다. " if unheard else "")
                        + "이번 말이 정정·추가 조건이면 반영해서 다시 답하고, 새 질문이면 그것에 답해라. "
                          "이미 말한 내용은 반복하지 마라.]")
                self.show("나", text)
                self.barge_text = text
                if still_talking:
                    self.barge_in()
            elif decision == "stop":
                self.show("나", text)
                self.stopped_by_user()
                self.barge_in()                      # go quiet and keep listening (no new request)
        except Exception:
            log.exception("barge-in judgement failed")
        finally:
            self.capture = None if self.capture is cap else self.capture
            self.hold.clear()
            self.duck = 1.0
            self.barge_judging = False
            if decision in ("ignore", "continue") and self.state != IDLE:
                self.ui_q.put(("state", SPEAKING if self.play_lock.locked() else THINKING, None))

    def speech_threshold(self) -> float:
        """RMS a frame needs to count as speech. 2.5 x the noise floor, but with the TV on all the time the floor
        learns the TV itself (~900) and 2.5 x that (~2250) is above the user's own voice (1400-2200 in the 04:17 /
        04:36 recordings): a command right after the last one opened no phrase at all (04:39:30-48, nothing logged).
        So past a loud floor only a margin over it is asked; TV-only phrases are then dropped by the speaker check."""
        nf = self.noise_floor
        return max(CONFIG["min_speech_rms"], min(nf * CONFIG["speech_over_noise"], nf * 1.2 + 200))

    def feed_capture(self, cap: dict, frame: np.ndarray, rms: float) -> None:
        """Endpointing in audio time (frame counts), not wall-clock time. No echo gate here: a reply that
        starts the instant we stop talking must be heard; an echo tail is stripped from the transcript."""
        _echo, ref = self.echo_estimate()
        threshold = self.speech_threshold()
        sec = FRAME / ENGINE_RATE
        cap["max_rms"], cap["thr"] = max(cap.get("max_rms", 0.0), rms), threshold   # diagnostics
        duplex = cap.get("duplex")
        if not cap["started"]:
            cap["waited"] += sec
            # input channel: while we play, our own residual echo must not open a phrase
            start_thr = max(threshold, _echo * CONFIG["duplex_echo_margin"]) if duplex else threshold
            if rms >= start_thr and self.vad_p < CONFIG["vad_start_p"]:      # loud but not speech: diagnostics
                self.vad_blocked = getattr(self, "vad_blocked", 0.0) + sec
                self.vad_blocked_p = max(getattr(self, "vad_blocked_p", 0.0), self.vad_p)
            if rms >= start_thr and self.vad_p >= CONFIG["vad_start_p"]:     # loud AND speech
                cap["started"], cap["silence"] = True, 0.0
                cap.setdefault("start_t", time.time())
                cap["frames"] = list(self.ring[-12:])               # ~1 s pre-roll from the ring
                if not duplex:
                    self.ui_q.put(("state", LISTENING, "🎤 듣는 중… (말씀하세요)"))
            elif cap["waited"] > cap["timeout"]:
                cap["done"].set()                                   # result stays None
            elif ref < 800:                                         # learn the room, not our echo
                self.noise_floor = 0.95 * self.noise_floor + 0.05 * rms
            return
        cap["frames"].append(frame)
        sustain = max(threshold * CONFIG["sustain_ratio"], self.noise_floor * 1.5)   # hysteresis
        if cap.get("barge"):                       # we may still be talking (softly): don't count our echo
            sustain = max(sustain, _echo * CONFIG["barge_echo_margin"])
        elif duplex:
            sustain = max(sustain, _echo * CONFIG["duplex_echo_margin"])
        if rms >= sustain and self.vad_p >= CONFIG["vad_keep_p"]:   # TV music alone no longer holds it open
            cap["silence"] = 0.0
            cap["voiced"] = cap.get("voiced", 0.0) + sec
            if cap.get("barge") and cap["voiced"] >= CONFIG["barge_hold_sec"] and not self.hold.is_set():
                self.hold.set()                    # a long remark is rarely just '응': pause until judged
                log.info("barge-in: user still talking, pausing playback")
        else:
            cap["silence"] += sec
        too_long = len(cap["frames"]) * sec > cap.get("max_sec", CONFIG["max_utterance_sec"])
        cap["too_long"] = too_long                 # ended by the length cap: usually the TV kept it open
        if cap["silence"] >= CONFIG["silence_sec"] or too_long or cap.get("user_gone"):
            if cap.get("voiced", 0.0) < CONFIG["min_voiced_sec"]:      # a click or cough: keep waiting
                if cap.get("barge"):                                   # a false barge-in: nothing to keep
                    cap["done"].set()
                    return
                cap["waited"] += len(cap["frames"]) * sec              # that time still counts as waiting
                cap["noise_resets"] = cap.get("noise_resets", 0) + 1
                cap.update(started=False, frames=[], pre=[], voiced=0.0, silence=0.0)
                cap.pop("start_t", None)
                cap.pop("user_gone", None)
                if not duplex:
                    self.ui_q.put(("state", LISTENING, None))
                return
            cap["result"] = np.concatenate(cap["frames"])
            cap["done"].set()

    # ── the user's own input channel (duplex_input) ──
    def input_status(self, text: str) -> None:
        self.ui_q.put(("input", text, None))

    def new_segment(self) -> dict:
        seg = {"started": False, "pre": [], "frames": [], "t0": time.time(), "timeout": float("inf"),
               "waited": 0.0, "silence": 0.0, "done": threading.Event(), "result": None, "duplex": True,
               "max_sec": CONFIG["max_utterance_sec"]}
        self.watch_speaker(seg)                       # ends the phrase when the user stops but the TV doesn't
        self.watch_stop(seg)                          # '그만 그만 그만해…' over us: stop before the phrase ends
        return seg

    def watch_stop(self, seg: dict) -> None:
        """While we speak or think, peek at a phrase that is still going on. 19:59 '그건 TV 소리야 … 그만해 그만해
        그만하라고' ran 12.7 s and only then stopped us: the user kept repeating it because nothing happened. Every
        ~1.5 s of new audio (from 2 s on) the phrase so far is written down; a stop / 'that's wrong' / 'not called'
        stops us right away. The finished phrase is still handled as usual (a new request in it is not lost)."""
        sec = FRAME / ENGINE_RATE
        first, step = int(CONFIG.get("early_stop_after_sec", 2.0) / sec), int(1.5 / sec)

        def run() -> None:
            nxt = first
            while not seg["done"].wait(0.3):
                frames = seg.get("frames") or []
                if not seg.get("started") or not self.barge_ok or len(frames) < nxt:
                    if not seg.get("started"):
                        nxt = first
                    continue
                nxt = len(frames) + step
                audio = np.concatenate(frames)
                if self.speaker.active:
                    ok, _su, _sb = self.speaker.check(audio, strict=True)
                    if not ok:
                        continue
                try:
                    text = transcribe(audio, second_pass=False)
                except RuntimeError:
                    continue
                if not self.barge_ok or seg["done"].is_set() and seg.get("result") is None:
                    return
                t = re.sub(r"[.,!?~…]+", " ", text)
                if barge_intent(t) == "stop" or is_oops_reaction(t) or is_not_called(t) or tail_stop(t):
                    log.info("early stop while the phrase goes on (%.1fs): %s", len(frames) * sec, text)
                    seg["early_stopped"] = text
                    self.input_status("✋ 멈췄어요")
                    self.stopped_by_user()
                    self.barge_in()
                    return

        threading.Thread(target=run, daemon=True).start()

    def feed_input(self, asr: np.ndarray, rms: float) -> None:
        """Audio thread: cut the mic into phrases continuously; each finished phrase goes to input_worker."""
        seg = self.seg
        if seg is None:
            seg = self.seg = self.new_segment()
        was_started = seg["started"]
        self.feed_capture(seg, asr, rms)
        if seg["started"] and not was_started:
            seg["busy_at_start"] = self.barge_ok
            self.input_status("🗣 말씀 듣는 중…")
        elif was_started and not seg["started"]:
            self.input_status("👂 듣고 있어요")               # a click or cough, not a phrase
        if seg["done"].is_set():
            self.seg = None
            if seg["result"] is not None:
                self.input_status("✍️ 받아 적는 중…")
                self.seg_q.put(seg)

    def input_worker(self) -> None:
        while True:
            seg = self.seg_q.get()
            self.worker_busy = True
            try:
                self.handle_segment(seg)
            except Exception:
                log.exception("input phrase failed")
            finally:
                self.worker_busy = False

    def handle_segment(self, seg: dict) -> None:
        """One phrase from the input channel: is it the user? what did they say? and what should happen now."""
        audio = seg["result"]
        if self.state == IDLE:                            # the conversation ended meanwhile
            self.input_status("💤 F8 또는 \"Hey Hermes\"로 불러 주세요")   # not left at '받아 적는 중…'
            return
        # strict only while we are still talking NOW: a reply that began on our last word but is judged after we
        # stopped is an answer, not an interruption (16:55 '계속' x2 dropped as 'not the user' under the strict rule)
        ok, su, sb = self.speaker.check(audio, lenient=not self.barge_ok, strict=bool(self.barge_ok))
        pre_text = None
        if not ok and self.awaiting_approval:
            # waiting for 응/아니 to '실행할까요?': read it by its words even inside TV sound (18:02 '어 실행해, 그래 실행'
            # was in a 30-s TV stretch with no clearly-user window, and the request was denied by timeout)
            try:
                heard = transcribe(self.speaker.trim_to_user(audio))
            except RuntimeError:
                heard = ""
            if approval_intent(heard, clear_only=True):
                log.info("input: approval answer kept on its words (user %.2f, background %.2f): %s", su, sb, heard)
                ok, pre_text = True, heard
        if not ok and not self.barge_ok and len(audio) < 7 * ENGINE_RATE and self.speaker.maybe_user(audio):
            # A short phrase that sounds a bit like the user while we wait for their answer: 1.5-s windows mix the
            # TV into a 0.8-s '계속' (0.70 vs 0.69). Write it down and keep it only if it is an answer or a command.
            try:
                pre_text = transcribe(self.speaker.trim_to_user(audio))
            except RuntimeError:
                pre_text = ""
            if is_reply_like(pre_text):
                log.info("input: short reply kept on its words (user %.2f, background %.2f): %s", su, sb, pre_text)
                ok = True
            else:
                log.info("input: sounded a bit like the user but is not a reply (%s) - ignored", pre_text[:60])
        if not ok:
            self.last_reject_t = time.time()
            log.info("input: not the user (user %.2f, background %.2f) - ignored %.1fs", su, sb,
                     len(audio) / ENGINE_RATE)
            save_utterance(audio, "", "other-voice")
            self.input_status("🚫 다른 목소리(TV) — 무시했어요")
            return
        raw = audio
        # the window-by-window trim costs 0.5-2 s: not when the whole phrase is clearly the user (no TV around it)
        # or when it was already written down above
        clear = su >= CONFIG["speaker_strong_sim"] and su - sb >= CONFIG["speaker_strong_margin"]
        if not pre_text and not clear:
            audio = self.speaker.trim_to_user(audio)
        t = time.time()
        try:
            # no Whisper re-check over the app: it took 39.5 s on TV sound while the news played (19:33)
            text = pre_text if pre_text else transcribe(audio, second_pass=not (self.barge_ok or seg.get("busy_at_start")))
        except RuntimeError as exc:                      # 'no speech was heard': a noise, not words
            log.info("input: no words in %.1fs (%s)", len(audio) / ENGINE_RATE, exc)
            self.input_status("👂 듣고 있어요")
            return
        if pre_text is None and text and looks_like_request(text) and not is_not_called(text) \
                and len(audio) >= 2 * ENGINE_RATE:
            # passed the plain voice check (no rescue) and is a real request: one more sample of the user's voice
            threading.Thread(target=self.speaker.learn_user, args=(audio,), daemon=True).start()
        busy = self.barge_ok                             # we are speaking / thinking right now
        if seg.get("early_stopped") and (barge_intent(text) == "stop" or tail_stop(text)) and not is_not_called(text):
            log.info("ASR (already stopped early): %s", text)
            return
        self.last_asr = (round(time.time() - t, 2), round(len(audio) / ENGINE_RATE, 1))
        log.info("ASR %.1fs (%.1fs audio)%s: %s", time.time() - t, len(audio) / ENGINE_RATE,
                 " [over the app]" if busy or seg.get("busy_at_start") else "", text)
        save_utterance(raw, text, "over" if busy else "")
        start_t = seg.get("start_t", time.time())
        near_play = busy or seg.get("busy_at_start") or \
            start_t - self.last_play_end < self.playback_tail() + 1.0
        if text and near_play and same_as_spoken(text, self.last_spoken):
            log.info("input: our own voice echoed back: %s", text)
            threading.Thread(target=self.speaker.learn_app, args=(raw,), daemon=True).start()
            self.input_status("🔁 제 목소리가 들어왔어요 — 무시")
            return
        if text and near_play:
            stripped = remove_echo(strip_echo(text, self.last_spoken), self.recent_spoken())
            if stripped != text:
                log.info("removed our own echo: %s -> %s", text, stripped)
            if norm(text) and len(norm(stripped)) <= 1:          # it was all our own voice
                threading.Thread(target=self.speaker.learn_app, args=(raw,), daemon=True).start()
                self.input_status("🔁 제 목소리가 들어왔어요 — 무시")
                return
            text = stripped
        if not norm(text):
            self.input_status("👂 듣고 있어요")
            return
        if is_vocab_noise(text, busy=self.barge_ok or bool(seg.get("busy_at_start"))):
            # the recognizer printed its own hint words on TV sound: '메모장, 헤르메스' cut off the news (19:33)
            log.info("input: only the recognizer's hint words (noise) - ignored: %s", text)
            self.input_status("📺 잡음이라서 무시했어요")
            return
        if seg.get("too_long") and len(norm(text)) > 60:
            # The TV kept the phrase open for 30 s. Before dropping it, cut down to the clearly-user windows only:
            # 17:32 '아니 아니 그거는 내가 한 소리가냐, 티비 소리야 무시하라고' was dropped whole (76 chars with TV).
            core = self.speaker.trim_strict(raw)
            short = ""
            if core is not None and len(core) < len(audio):
                try:
                    short = transcribe(core)
                except RuntimeError:
                    short = ""
            if short and len(norm(short)) > 60:
                # still long (the user spoke before AND after a TV stretch): the opening sentences are theirs
                lead, n = [], 0
                for s in re.split(r"(?<=[.?!])\s+", short.strip()):
                    if lead and n + len(norm(s)) > 45:
                        break
                    lead.append(s)
                    n += len(norm(s))
                short = " ".join(lead)
            if short and len(norm(short)) <= 60:
                log.info("runaway phrase cut to the user's part: %r -> %r", text[:80], short)
                text = short
            else:
                log.warning("runaway phrase (%.0fs, %d chars) ignored", len(audio) / ENGINE_RATE, len(norm(text)))
                self.input_status("🚫 주변 소리가 섞인 긴 소리 — 무시")
                return
        if not busy:                                     # we are listening: that's the next request
            self.show("나", clean_utterance(text))               # the chat shows what will actually be sent
            self.input_status("✅ 들었어요")
            self.text_q.put(text)
            return
        if is_oops_reaction(text) and not self.awaiting_approval:
            # '아니아니아니' / '그만그만' while we talk or think: we got something wrong - stop and listen again
            log.info("input over the app: the user says we got it wrong - stopping to listen: %s", text)
            self.show("나", clean_utterance(text))
            self.input_status("🙇 잘못했네요 — 다시 들을게요")
            self.resume, self.resume_ok = None, False
            self.text_q.put(text)
            self.barge_in()
            return
        decision = barge_intent(text)
        if decision == "interrupt" and su < CONFIG["speaker_accept_sim"] and not is_directed_at_us(text):
            # 18:33-18:34: four TV lines in a voice close to the user's ('가축이라서 그렇다고요', '군대 모습이 있길래…')
            # each cut off '에너지 섹터 뉴스 정리해 줘'. While we work, only a command, a correction, a stop or words
            # said to us interrupt; TV chatter is dropped and the work goes on.
            log.info("input over the app: not said to us (user %.2f) - ignored: %s", su, text[:80])
            self.input_status("📺 TV 소리 같아서 무시했어요")
            return
        if not CONFIG["voice_barge"]:                    # no interrupting: answer it after this reply
            self.show("나", clean_utterance(text))
            log.info("input over the app, queued: %s", text)
            self.input_status("⏸ 지금 답이 끝나면 처리할게요")
            self.text_q.put(text)
            return
        log.info("input over the app judged: %s | %s", decision, text)
        if decision in ("continue", "ignore"):
            self.input_status("👍 맞장구 — 계속 말할게요")
            return
        self.show("나", clean_utterance(text))
        if decision == "stop":
            self.input_status("✋ 멈췄어요")
            self.stopped_by_user()
            self.barge_in()
            return
        ctx = self.turn_ctx                              # a question / correction: stop and answer that
        if is_not_called(text):                          # '안 불렀다고': stop what we're doing, the loop ends it
            self.input_status("🙇 잘못 들었네요 — 들어갈게요")
            self.text_q.put(text)
            self.barge_in()
            return
        if ctx and not ctx["said"] and not self.awaiting_approval and is_restatement(ctx["request"], text):
            # 20:20 '응급증 시 브리핑 좀 해줘봐' (misheard) then '미국 증시 브리핑을 하니까': the same request said again,
            # not a new one. The misheard one went to the background, ran 216 s and read a KOSPI briefing afterwards.
            log.info("input over the app: the last request said again - replacing it: %s -> %s",
                     ctx["request"][:60], text[:60])
            self.cancel_jobs("restated")
            self.barge_note = (f"[음성 앱 메모: 직전 요청 '{ctx['request'][:120]}'은 잘못 알아들은 것이다. 그 내용은 버리고 "
                               "이번 말만 기준으로 답해라.]")
            self.input_status("↪ 다시 말씀하신 걸로 할게요")
            self.text_q.put(text)
            self.barge_in()
            return
        if ctx and not ctx["said"] and not is_correction(text) and not self.awaiting_approval:
            # A NEW request while we are still working on the last one (nothing answered yet): keep that one
            # running in the background and take this one now, instead of throwing the first away.
            log.info("input over the app: new request while working - previous one goes to the background: %s",
                     text[:80])
            self.input_status("⏩ 하던 작업은 계속 — 이 말 먼저 들을게요")
            self.detach_request = True
            self.text_q.put(text)
            return
        if ctx:
            said, unheard = self.heard_so_far(ctx)
            self.barge_note = (
                f"[음성 앱 메모: 사용자가 직전 요청 '{ctx['request'][:200]}'에 대한 답을 "
                + (f"듣다가 '{said}'까지 들은 시점에 끼어들었다. " if said else "기다리던 중(아직 답 전) 끼어들었다. ")
                + (f"그 문장의 뒷부분 '{unheard[:120]}'은 못 들었다. " if unheard else "")
                + "이번 말이 정정·추가 조건이면 반영해서 다시 답하고, 새 질문이면 그것에 답해라. "
                  "이미 말한 내용은 반복하지 마라.]")
        self.input_status("↪ 끼어들기 — 이 말에 답할게요")
        self.resume_ok = True                            # if this turns out to be the TV, the cut answer comes back
        self.text_q.put(text)
        self.barge_in()

    def drain_input(self) -> None:
        self.seg = None
        for q in (self.seg_q, self.text_q):
            while True:
                try:
                    q.get_nowait()
                except queue.Empty:
                    break

    def hear_input(self, timeout: float) -> str | None:
        """Next thing the user said on the input channel (None after `timeout` of silence, or F8). Waiting
        is extended while they are mid-phrase or it is being transcribed (other voices: 30 s at most)."""
        self.set_state(LISTENING)
        if self.text_q.empty() and not (self.seg and self.seg.get("started")) and not self.worker_busy:
            self.input_status("👂 듣고 있어요")
        deadline = time.time() + timeout
        hard_stop = deadline + 30
        self.vad_blocked, self.vad_blocked_p = 0.0, 0.0
        while True:
            try:
                return self.text_q.get(timeout=0.1)
            except queue.Empty:
                pass
            if self.interrupt.is_set():
                return None
            self.reap_jobs()
            if not self.job_q.empty() and not (self.seg and self.seg.get("started")) and not self.worker_busy:
                return self.job_q.get_nowait()           # a background answer is ready (user not mid-sentence)
            now = time.time()
            if (self.seg is not None and self.seg.get("started")) or self.worker_busy or not self.seg_q.empty():
                deadline = min(hard_stop, max(deadline, now + 1.0))
            if now > deadline and self.running_background():
                # don't end the conversation while a request is still being worked on: its answer comes here
                deadline, hard_stop = now + 5, now + 35
                self.input_status("⏳ 작업 진행 중 — 그동안 말씀하셔도 돼요")
                continue
            if now > deadline:
                log.info("no phrase heard in %.0fs (noise floor %.0f, speech threshold %.0f; loud but not speech "
                         "by VAD %.1fs, best %.2f)", timeout, self.noise_floor, self.speech_threshold(),
                         getattr(self, "vad_blocked", 0.0), getattr(self, "vad_blocked_p", 0.0))
                return None

    def playback_tail(self) -> float:
        """How long after the last written sample our voice is still audible (TV / output delay). The measured
        echo delay jumps around (0.32-0.88 s in one session), so it can only make this longer, never shorter."""
        return min(1.5, max(CONFIG["playback_tail_sec"], self.echo_delay or 0.0))

    def resume_early_speech(self, cap: dict) -> None:
        """Replies often start the moment our voice stops, before this listen began: the TV plays our voice
        ~0.8 s late, and wrapping up a turn or a dismissed interruption takes a moment. Those first words are
        already in the ring, so start the capture with them instead of waiting for the next loud frame (which
        only brought back ~1 s and lost the rest, or nothing at all for a short '응 계속해')."""
        meta, ring = self.ring_meta, self.ring
        n = min(len(meta), len(ring))
        if not n:
            return
        meta, ring = meta[-n:], ring[-n:]
        # before this: our own voice still coming back through the TV; and never re-hear consumed audio
        since = max(self.last_play_end + self.playback_tail() - 0.1, self.consumed_until)
        idx = [i for i, (t, _) in enumerate(meta) if t >= since]
        if not idx:
            return
        thr = self.speech_threshold()
        voiced = [i for i in idx if meta[i][1] >= thr]
        sec = FRAME / ENGINE_RATE
        if len(voiced) * sec < CONFIG["min_voiced_sec"]:
            return
        first = max(idx[0], voiced[0] - 4)
        cap.update(started=True, frames=list(ring[first:]), voiced=len(voiced) * sec,
                   silence=(n - 1 - voiced[-1]) * sec, start_t=meta[voiced[0]][0])
        log.info("listen: picked up %.1fs of speech that began %.2fs after playback, before listening started",
                 (n - first) * sec, meta[voiced[0]][0] - self.last_play_end)

    def watch_speaker(self, cap: dict) -> None:
        """With the TV on, the level never drops, so the capture ran on until the 30-s cap. Every ~0.4 s
        check whether the newest 1.5 s still sounds like the enrolled user; once they were heard and then
        haven't been for speaker_gone_sec, end the capture (the TV part is trimmed afterwards)."""
        if not self.speaker.active:
            return
        sec = FRAME / ENGINE_RATE
        need = int(1.5 / sec)
        # a pause mid-sentence over the TV dips to ~0.6 ('그건 내가 | 가 티비를…' got split): only clear drops count
        hi, lo = CONFIG["speaker_trim_sim"], CONFIG["speaker_edge_sim"]

        def run() -> None:
            seen = low_since = None
            checked = 0
            while not cap["done"].wait(0.4):
                frames = cap.get("frames") or []
                if len(frames) < checked:                    # a click was discarded: start over
                    seen = low_since = None
                    checked = 0
                if not cap.get("started") or len(frames) < need or len(frames) == checked:
                    continue
                checked = len(frames)
                s = self.speaker.user_sim(np.concatenate(frames[-need:]))
                if s is None:
                    continue
                if s >= hi:
                    seen, low_since = checked, None
                elif s < lo and seen is not None:
                    low_since = checked if low_since is None else low_since
                    if (checked - low_since) * sec >= CONFIG["speaker_gone_sec"]:
                        log.info("speaker: user stopped talking (now %.2f) while other sound goes on - ending capture", s)
                        cap["user_gone"] = True
                        return
                else:
                    low_since = None

        threading.Thread(target=run, daemon=True).start()

    def listen_once(self, timeout: float, max_sec: float | None = None) -> np.ndarray | None:
        """Record one utterance (None on timeout or user cancel); max_sec caps its length."""
        self.set_state(LISTENING)
        cap = {"started": False, "pre": [], "frames": [], "t0": time.time(), "timeout": timeout,
               "waited": 0.0, "silence": 0.0, "done": threading.Event(), "result": None,
               "max_sec": max_sec or CONFIG["max_utterance_sec"]}
        # Our voice is still coming out of the TV for a moment: don't start a capture on that tail. Frames keep
        # going into the ring meanwhile, so a reply that starts right away is picked up below, not lost.
        wait = self.last_play_end + self.playback_tail() - time.time()
        if 0 < wait <= 2.0:
            time.sleep(wait)
        self.resume_early_speech(cap)
        self.capture = cap
        self.watch_speaker(cap)
        hard_deadline = cap["t0"] + timeout + CONFIG["max_utterance_sec"] + 5
        outcome = "?"
        try:
            while not cap["done"].wait(0.1):
                if self.interrupt.is_set():
                    outcome = "interrupted"
                    return None
                # The frame-driven checks need frames; only if the mic stream really stalls, time out here.
                if time.time() > (cap["t0"] + timeout + 5 if not cap["started"] else hard_deadline):
                    outcome = "wall-clock timeout (mic stalled?)"
                    return None
            outcome = "speech" if cap["result"] is not None else "no speech"
            self.last_capture = cap
            return cap["result"]
        finally:
            self.capture = None
            self.consumed_until = time.time()             # never picked up again as 'early speech'
            since_play = cap.get("start_t", 0) - self.last_play_end if cap.get("start_t") else None
            log.info("listen: %s | waited %.1fs, frames %d, max rms %.0f vs thr %.0f, noise %.0f, resets %d, "
                     "start %.2fs after playback, echo gain %.2f delay %s", outcome, cap.get("waited", 0),
                     len(cap.get("frames", [])), cap.get("max_rms", 0), cap.get("thr", 0), self.noise_floor,
                     cap.get("noise_resets", 0), since_play if since_play is not None else -1, self.echo_gain,
                     self.echo_delay)

    def hear(self, timeout: float) -> str | None:
        """listen_once + transcription; '' when speech was unintelligible."""
        if CONFIG["duplex_input"]:
            return self.hear_input(timeout)
        deadline = time.time() + CONFIG["max_utterance_sec"] + 10
        while self.barge_judging and time.time() < deadline:   # the user is mid-sentence over our last words
            time.sleep(0.05)
        if self.barge_text is not None:                        # judged as a real interruption: that's the reply
            text, self.barge_text = self.barge_text, None
            self.interrupt.clear()
            return text
        deadline = time.time() + timeout
        hard_stop = deadline + 30                          # other voices can extend the wait this much at most
        attempts = 0
        while attempts < 3:
            barged = False
            audio = self.listen_once(timeout)
            if audio is None:
                return None
            ok, su, sb = self.speaker.check(audio)
            if not ok:                                     # TV / other people: not for us, keep listening
                log.info("speaker: not the user (user %.2f, background %.2f) - ignored %.1fs", su, sb,
                         len(audio) / ENGINE_RATE)
                save_utterance(audio, "", "other-voice")
                # time spent hearing the TV is not the user's silence: give that time back (up to 30 s total)
                extra = min(len(audio) / ENGINE_RATE + 1.0, max(0.0, hard_stop - deadline))
                deadline += extra
                timeout = deadline - time.time()
                if timeout < 1.5:
                    return None
                continue
            raw = audio                                    # saved whole: shows what trimming removed
            audio = self.speaker.trim_to_user(audio)       # TV before/after the user's words: cut off
            attempts += 1
            self.set_state(THINKING, "💭 받아 적는 중…")
            t = time.time()
            text = transcribe(audio)
            self.last_asr = (round(time.time() - t, 2), round(len(audio) / ENGINE_RATE, 1))
            log.info("ASR %.1fs (%.1fs audio)%s: %s", time.time() - t, len(audio) / ENGINE_RATE,
                     " [barge-in]" if barged else "", text)
            save_utterance(raw, text)
            if (getattr(self, "last_capture", None) or {}).get("too_long") and len(norm(text)) > 60:
                # 30 s without a pause and a wall of text: the TV/room talked over the request. Sending that
                # to Hermes starts minutes of work on noise (or a model switch picked out of the babble).
                log.warning("runaway capture (%.0fs, %d chars) not sent to Hermes", len(audio) / ENGINE_RATE,
                            len(norm(text)))
                return ""
            if text and same_as_spoken(text, self.last_spoken):
                log.info("discarded as echo of our own speech: %s", text)    # never answer ourselves
                continue
            cap = getattr(self, "last_capture", None) or {}
            near_playback = barged or (cap.get("start_t", 0) - self.last_play_end < 1.5)
            stripped = strip_echo(text, self.last_spoken) if text and near_playback else text
            if stripped != text:
                log.info("stripped echo prefix: %s -> %s", text, stripped)
                if not norm(stripped):
                    continue
                text = stripped
            if text:
                self.show("나", text)
            return text
        return ""

    # ── session control ──
    def start_session(self) -> None:
        with self.lock:
            if self.session_thread and self.session_thread.is_alive():
                return
            self.interrupt.clear()
            self.session_thread = threading.Thread(target=self.session_loop, daemon=True)
            self.session_thread.start()

    def on_hotkey(self) -> None:
        if self.state == IDLE:
            log.info("hotkey: start")
            self.start_session()
        elif self.state in (THINKING, SPEAKING):
            log.info("hotkey: barge-in")
            self.barge_in()
        else:                                        # listening -> end the conversation
            log.info("hotkey: stop listening")
            self.interrupt.set()

    def stopped_by_user(self) -> None:
        """'그만': the answer is not wanted. Never bring it back, and tell Hermes so with the next message -
        20:20 '됐어 됐어. 말해.' after '그만 그만' made Hermes read the whole news briefing again from the start."""
        self.resume, self.resume_ok = None, False
        ctx = self.turn_ctx
        req = f"'{ctx['request'][:120]}'" if ctx else "직전 요청"
        self.barge_note = (f"[음성 앱 메모: 사용자가 {req}에 대한 답을 '그만'이라며 중간에 멈췄다. 그 답을 처음부터 "
                           "다시 하거나 이어서 하지 마라. 이번 말에만 답해라.]")

    def barge_in(self) -> None:
        self.interrupt.set()
        resp = self.http_resp
        if resp is not None:
            try:
                resp.close()                         # disconnect = Hermes interrupts the turn
            except Exception:
                pass

    def pick_session(self) -> str:
        """Continue the previous conversation if it ended within conversation_memory_min, else start fresh."""
        keep = CONFIG["conversation_memory_min"]
        last_id, last_at = CONFIG.get("last_session_id"), float(CONFIG.get("last_session_at") or 0)
        if last_id and keep != 0 and (keep < 0 or time.time() - last_at < keep * 60):
            self.session_turns = int(CONFIG.get("last_session_turns") or 0)
            if self.session_turns >= CONFIG["conversation_max_turns"]:
                return self.fresh_session(f"{self.session_turns} turns")
            tokens = hermes_context_tokens(last_id)        # the turn counter resets with app restarts; this doesn't
            if tokens and tokens >= CONFIG["rollover_tokens"]:
                return self.fresh_session(f"{tokens} tokens - before Hermes has to compact")
            if CONFIG.get("last_session_model", "default") != voice_model_key():
                return self.fresh_session(f"voice model is now {voice_model_key()}")   # a conversation keeps its model
            log.info("continuing conversation %s (%.0f min ago, %d turns)", last_id, (time.time() - last_at) / 60,
                     self.session_turns)
            return last_id
        self.session_turns = 0
        save_settings(last_session_turns=0, last_session_model=voice_model_key())
        return f"voice-{uuid.uuid4().hex[:16]}"

    def fresh_session(self, reason: str) -> str:
        """New Hermes conversation that still knows the last request/answer (one-shot note on the next message)."""
        new_id = f"voice-{uuid.uuid4().hex[:16]}"
        self.session_turns = 0
        save_settings(last_session_id=new_id, last_session_at=time.time(), last_session_turns=0,
                      last_session_model=voice_model_key())
        log.warning("new conversation (%s) -> %s", reason, new_id)
        if len(self.recent) >= 2:                          # several recent exchanges: carry them all over
            lines = " / ".join(f"사용자: '{q[:150]}' → 너: '{a[:200]}'" for q, a in self.recent)
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 대화가 길어져서 새 대화로 이어 간다. 최근 대화(오래된 것부터): {lines}. "
                "이번 말이 이어지는 이야기일 수 있으니 함께 보고 답해라. 이 메모 이야기는 꺼내지 마라.]")).strip()
        elif self.last_request or self.last_answer:
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 이전 대화가 길어지거나 꼬여서 새 대화로 이어 간다. 직전 요청: "
                f"'{self.last_request[:200]}', 직전 너의 답: '{self.last_answer[:300]}'. 이번 말이 그에 대한 정정이나 "
                "이어 말하기일 수 있으니 함께 보고 답해라.]")).strip()
        return new_id

    def session_loop(self) -> None:
        session_id = self.pick_session()
        log.info("session start %s", session_id)
        self.drain_input()                                 # nothing left over from the last conversation
        self.play(BEEP_START)
        if self.job_q.empty():
            # a notice the nightly run left (e.g. 'time to train the 9B') replaces the greeting, once
            self.say(take_pending_notice() or random.choice(CONFIG["greetings"]))  # greet instead of silently waiting
        # (called back to report a finished background job: hear() hands that over first)
        timeout, first, misses = CONFIG["first_listen_sec"], True, 0
        try:
            while True:
                self.interrupt.clear()
                note = ""
                try:
                    text = self.hear(timeout)
                    note, self.barge_note = self.barge_note, ""     # only for the message that interrupted
                except Exception as exc:
                    log.exception("ASR failed")              # details go to the log, never to the user
                    text = ""
                    if misses >= 1:                          # repeated: explain cause + fix once
                        self.say(explain_error(exc))
                        break
                if isinstance(text, JobEvent):               # a background request finished / needs approval
                    self.handle_job_event(text)
                    timeout = CONFIG["followup_sec"]
                    first = False
                    continue
                if text is None or self.interrupt.is_set():
                    if text is None and not self.interrupt.is_set():
                        # never vanish with a bare beep: say that we're going quiet and how to come back
                        self.say(CONFIG["no_speech_prompt"] if first else CONFIG["end_prompt"])
                    break
                if not text:                                  # unintelligible / ASR hiccup: ask again
                    misses += 1
                    if misses > 2:
                        break
                    self.say(CONFIG["not_understood_prompt"])
                    continue
                first, misses = False, 0
                timeout = CONFIG["followup_sec"]
                if is_end_command(text):
                    log.info("end of conversation by voice: %s", text)
                    break
                if is_restart_command(text):
                    self.say("앱을 다시 시작할게요. 잠시 후에 다시 불러 주세요.")
                    save_settings(last_session_id=session_id, last_session_at=time.time())
                    restart_app()
                if self.handle_speaker(text):
                    continue
                sc = strata_command(text)
                if sc:                                    # '스트라타 켜 줘 / 꺼 줘 / 켜져 있어?': by hand, here
                    self.handle_strata(sc)
                    continue
                res = getattr(self, "resume", None)
                if is_not_called(text) and res and time.time() - res["t"] < 90:
                    # the TV cut our answer off and the user says so: go back to it instead of leaving (19:33)
                    log.info("user says the interruption was the TV - resuming %d sentences: %s", len(res["unsaid"]),
                             text)
                    self.resume = None
                    self.cancel_jobs("not called")
                    self.say("아, 티비 소리였네요. 이어서 말할게요.")
                    chunk = res["unsaid"][:spoken_limit()]
                    self.more = res["unsaid"][spoken_limit():]
                    for s in chunk:
                        self.say(s)
                    if self.more:
                        self.say(CONFIG["more_prompt"])
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if is_oops_reaction(text) and not self.awaiting_approval:
                    # '아니아니아니', '그게 아니라': own the mistake, don't send it to Hermes, and listen for the fix.
                    # The next thing the user says is read as the correction of what we got wrong.
                    log.info("user says we got it wrong - listening for the correction: %s", text)
                    self.say(CONFIG["oops_ack"])
                    self.barge_note = ("[음성 앱 메모: 사용자가 방금 앱의 답을 '" + text[:40] + "'라며 끊었다. 직전 요청을 "
                                       "잘못 알아들었거나(주변 소리를 요청으로 착각했을 수도 있다) 답이 틀렸다는 뜻이다. "
                                       "직전 답을 되풀이하지 말고 이번 말을 기준으로 다시 이해해서 답해라.]")
                    timeout = CONFIG["question_followup_sec"]
                    continue
                if is_not_called(text) and request_in_not_called(text):
                    # 'TV 소리 듣지 말고 미국 증시 브리핑 해': drop what the TV started, answer the real request
                    real = request_in_not_called(text)
                    log.info("user says the last one was the TV, real request: %s -> %s", text, real)
                    self.cancel_jobs("not called")
                    self.say("아, 티비 소리였네요.")
                    text = real
                elif is_not_called(text):                 # '안 불렀다고' / '그건 티비 소리라고': our mistake
                    log.info("user says we were not called: %s", text)
                    self.cancel_jobs("not called")
                    self.say("아, 제가 잘못 들었네요. 들어갈게요.")
                    break
                if (is_tv_like(text) or not looks_like_request(text)) and not self.awaiting_model and \
                        not self.awaiting_voice:
                    # 04:30 '내 내가 봉쇄했는데', TV dialogue: not a question, not a command, not said to us
                    log.info("not a request (not sent to Hermes): %s", text)
                    self.input_status("📺 요청이 아닌 것 같아서 넘겼어요")
                    continue
                if self.running_background() and re.search(
                        r"((작업|찾던|아까|그거|백그라운드).*(취소|그만|멈춰|중단|관둬))|((취소|중단)해.*(작업|찾던))", text):
                    self.cancel_jobs(f"by voice: {text[:60]}")
                    self.say("진행 중이던 작업을 취소했어요.")
                    continue
                if is_stop_request(text):                 # '그만해 때려쳐': stop here, never a request to Hermes
                    log.info("stop by voice (not sent to Hermes): %s", text)
                    self.resume = None                        # a stopped answer never comes back
                    self.say(CONFIG["stop_ack"])
                    continue
                follow = followup_kind(text)
                if self.more and (is_more_command(text) or follow):   # '계속' -> the next part of the long answer
                    chunk, self.more = self.more[:spoken_limit()], \
                        self.more[spoken_limit():]
                    for s in chunk:
                        self.say(s)
                    if self.more:
                        self.say(CONFIG["more_prompt"])
                        timeout = CONFIG["question_followup_sec"]
                    continue
                mem = memory_command(text)
                if mem is not None:
                    session_id = self.handle_memory(mem, session_id)
                    continue
                if self.handle_escalation_default(text):
                    continue
                if self.handle_model(text):
                    if self.awaiting_model:                   # list read out: give time to pick one
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if self.handle_voice(text):
                    if self.awaiting_voice:                   # tour finished: give time to pick a name
                        timeout = CONFIG["question_followup_sec"]
                    continue
                if self.extras.handle(text):             # media / timers / notes: instant, no Hermes
                    continue
                if self.handle_volume(text):
                    continue
                if note:                                 # interrupted mid-answer: tell Hermes where it stopped
                    self.turn_note = (self.turn_note + " " + note).strip()
                if follow and self.last_answer:          # '계속해' / '더 자세히': go on, don't start over
                    said = self.last_answer[-400:]
                    self.turn_note = (self.turn_note + " " + (
                        f"[음성 앱 메모: 사용자는 바로 앞 답('{said}')에 이어서 더 듣고 싶어 한다. "
                        + ("이번에는 같은 주제를 더 자세하고 구체적으로 풀어서 말해라. "
                           if follow == "detail" else "아직 말하지 않은 다음 내용을 이어서 말해라. ")
                        + "이미 말한 문장과 항목은 절대 반복하지 말고 처음부터 다시 요약하지 마라. 이미 찾아 둔 결과로 "
                          "충분하면 다시 검색하지 말고 바로 말해라. 이번 답은 6~10문장까지 괜찮다.]")).strip()
                    log.info("follow-up (%s) of the last answer: %s", follow, text)
                if CONFIG.get("last_session_model", "default") != voice_model_key():
                    # the voice model changed (by voice or the settings panel): a Hermes conversation keeps the
                    # model it started with, so continue in a new one that knows the last exchange
                    session_id = self.fresh_session(f"voice model is now {voice_model_key()}")
                request = text
                self.keep_rule_line = False
                raw_note = ""
                if CONFIG["clean_requests"]:
                    request = clean_utterance(text)
                    # '날짜 알려줘 아 아니다 요일 알려줘': Hermes' tidy line tends to merge both; ours keeps the last
                    self.keep_rule_line = request != text and bool(_CORRECTION.search(" " + text))
                    refined = None
                    if CONFIG.get("refine_requests"):
                        t = time.time()
                        self.input_status("✏️ 말한 내용 정리하는 중…")
                        refined = refine.refine(text, timeout=CONFIG["refine_timeout_sec"])
                        self.last_refine = round(time.time() - t, 2)
                        log.info("refine %.1fs: %r -> %r", time.time() - t, text, refined)
                        if refined:
                            request = refined
                    if CONFIG.get("refine_requests"):
                        self.input_status("✅ 정리했어요")
                    if request != text:
                        log.info("cleaned request: %s -> %s", text, request)
                        self.ui_q.put(("edit_line", "나", request))   # the chat shows the tidied sentence itself
                        # the tidy sentence leads; the raw transcript rides along so nothing can be lost by tidying
                        what = ("사용자가 최종적으로 의도한 내용으로 정리한 것이다(말을 바꾼 부분은 마지막 것만 남김)"
                                if refined else "군더더기만 정리한 것이다")
                        # added only when this request really goes to Hermes (below): an app-handled command left it
                        # behind and the NEXT request carried the wrong transcript (05:00 '횟집' got '재미나이 닫아달라고')
                        raw_note = (f"[음성 인식 원문: '{text[:300]}' — 위 문장은 이 원문에서 "
                                    f"{what}. 뜻이 다르게 느껴지면 원문을 기준으로 판단해라.]")
                fixed = apply_term_fix(request, self.last_request)
                if fixed:                                # '연암이 아니라 연합': redo the last request, corrected
                    log.info("term fix of the last request: %r -> %r", self.last_request, fixed)
                    request = fixed
                    self.ui_q.put(("edit_line", "나", request))
                    self.turn_note = (self.turn_note + " " + "[음성 앱 메모: 직전 요청에서 잘못 들은 단어를 사용자가 "
                                      "바로잡아서 고친 요청이다. 직전 요청 대신 이것을 실행해라.]").strip()
                iso = isolate_command(request) if CONFIG.get("quick_pc_commands") else None
                if iso:                                  # the command alone; the rest was the TV / background
                    log.info("kept the command, dropped the rest as background: %r | dropped %r", iso[0], iso[1])
                    request = iso[0]
                    self.ui_q.put(("edit_line", "나", request))
                quick = quick_pc_command(request) if CONFIG.get("quick_pc_commands") else None
                if quick and self.run_quick(quick, request):
                    self.last_request = request          # so '○○이 아니라 △△' can still correct it
                    self.recent.append((request, "앱이 바로 처리함"))
                    continue
                if raw_note:
                    self.turn_note = (self.turn_note + " " + raw_note).strip()
                self.detached = False
                tier = 0                                 # step-up: start higher when the last answer missed
                if model_ladder() and self.last_answer:
                    if follow and getattr(self, "last_tier", 0):
                        tier = self.last_tier            # '계속해' stays with the model that answered
                    elif is_pushback(text):
                        tier = getattr(self, "last_tier", 0) + 1
                        log.info("pushback on the last answer -> one model up: %s", text[:80])
                answer = self.run_tiered(request, self.session_for_request(session_id), tier)
                if self.detached:                        # still running in the background: listen again now
                    self.detached = False
                    self.last_request = request
                    self.recent.append((request, "백그라운드에서 작업 중"))
                    timeout = CONFIG["followup_sec"]
                    continue
                if self.stalled:
                    # Hermes went silent (03:48: 5 min compacting a 45k-token history). Retry once, fresh.
                    self.stalled = False
                    self.interrupt.clear()
                    self.say(CONFIG["stall_retry_notice"])
                    session_id = self.fresh_session("Hermes stalled")
                    answer = self.run_turn(request, session_id)
                    if self.stalled:
                        self.stalled = False
                        self.interrupt.clear()
                        self.say("이번에도 응답이 없어요. 헤르메스나 로컬 모델이 바쁜 것 같으니 잠시 뒤에 다시 말해 주세요.")
                        continue
                if self.degenerate and not self.interrupt.is_set():
                    # The old conversation is broken: start clean, but WITH what was being talked about. Retrying
                    # just '레이가 아니라 R E A' in an empty conversation (01:54) gave an answer to nothing.
                    self.degenerate = False
                    session_id = self.fresh_session("degenerate reply")
                    answer = self.run_turn(request, session_id)
                self.degenerate = False
                if answer:
                    self.last_answer = answer
                if not follow:
                    self.last_request = request
                self.recent.append((request, answer or ""))
                self.session_turns += 1
                save_settings(last_session_turns=self.session_turns)
                tokens = hermes_context_tokens(session_id)
                if tokens and tokens >= CONFIG["rollover_tokens"]:
                    # Hermes compacts at ~45k tokens and that took 329 s on the local model (03:48). Move to a new
                    # conversation now, between turns: the app copies the recent exchanges over, no model call.
                    session_id = self.fresh_session(f"{tokens} tokens - before Hermes has to compact")
                if self.session_turns >= CONFIG["conversation_max_turns"]:
                    # 122 messages / 42k tokens: every interrupted turn made the local model re-read all of it
                    # (78 s of '잠시만요'). Start a new conversation, keeping the last exchange.
                    session_id = self.fresh_session(f"{self.session_turns} turns")
                tries = 0
                while self.promised_only and not self.interrupt.is_set() and tries < 2:
                    # it said it would do it but did nothing (17:22: twice in a row, then the app went quiet)
                    self.promised_only = False
                    tries += 1
                    log.warning("promise without action (%d): %r -> asking to actually do it", tries, answer[:80])
                    answer = self.run_turn(f"방금 '{answer[-160:]}'라고 말해 놓고 도구를 하나도 쓰지 않고 끝냈어. 그 말한 "
                                           f"일을 지금 실제로 도구(웹 검색 등)로 해서 결과를 바로 말해 줘(사용자 말: "
                                           f"'{text[:120]}'). 또 '하겠습니다', '확인 중입니다'라고만 하고 끝내지 마.",
                                           session_id)
                if self.promised_only and not self.interrupt.is_set():
                    log.warning("still only promising after %d nudges", tries)
                    self.say("죄송해요, 말로만 하고 실제로 찾지 못하고 있어요. 상위 모델에게 맡겨서 제대로 해 볼까요?")
                    timeout = CONFIG["question_followup_sec"]
                self.promised_only = False
                self.measure_echo_path()                 # refine TV -> phone delay/level from this answer
                if self.end_after_turn:                  # a game took the GPU: nothing can answer until it ends
                    self.end_after_turn = False
                    break
                if self.auto_escalate and not self.interrupt.is_set():   # preset: hand over without asking
                    self.auto_escalate = False
                    answer = self.run_turn("방금 난 오류를 기본으로 정해 둔 상위 모델에게 맡겨서 해결해줘.", session_id)
                if asks_question(answer) or self.more:   # model choice / approval / '계속?': give time
                    timeout = CONFIG["question_followup_sec"]
        finally:
            self.interrupt.clear()
            self.barge_text, self.barge_note = None, ""
            self.hold.clear()
            self.duck = 1.0
            self.barge_ok = False
            if self.jobs:                                # leaving: nothing keeps running or stays on screen
                self.cancel_jobs("conversation ended")
            self.play(BEEP_END)
            self.set_state(IDLE)
            self.drain_input()
            self.input_status("💤 F8 또는 \"Hey Hermes\"로 불러 주세요")
            save_settings(last_session_id=session_id, last_session_at=time.time())   # resume within N min
            self.measure_echo_path()
            gain_key = "echo_gain_aec" if self.aec is not None else "echo_gain"
            if abs(self.echo_gain - CONFIG.get(gain_key, 0.15)) > 0.02 or \
                    self.echo_delay != CONFIG.get("echo_delay"):
                save_settings(**{gain_key: round(self.echo_gain, 3)},  # keep the measured room echo
                              echo_delay=None if self.echo_delay is None else round(self.echo_delay, 2))
            log.info("session end %s (echo gain %.3f, delay %s, noise floor %.0f, speech threshold %.0f)", session_id,
                     self.echo_gain, self.echo_delay, self.noise_floor, self.speech_threshold())

    def handle_memory(self, cmd: tuple[str, int | None], session_id: str) -> str:
        """'새 대화 시작해' -> fresh session now; '대화 기억 시간 하루로' -> how long a conversation continues."""
        action, minutes = cmd
        if action == "reset":
            new_id = f"voice-{uuid.uuid4().hex[:16]}"
            save_settings(last_session_id=new_id, last_session_at=time.time())
            log.info("new conversation %s (was %s)", new_id, session_id)
            self.say("네, 새 대화로 시작할게요. 방금까지 나눈 이야기는 잊을게요.")
            return new_id
        save_settings(conversation_memory_min=minutes)
        if minutes == 0:
            self.say("알겠어요. 앞으로는 부를 때마다 새 대화로 시작할게요.")
        elif minutes < 0:
            self.say("알겠어요. 새 대화 시작하라고 하실 때까지 계속 이어서 기억할게요.")
        else:
            span = f"{minutes // 1440}일" if minutes % 1440 == 0 else \
                   f"{minutes // 60}시간" if minutes % 60 == 0 else f"{minutes}분"
            self.say(f"알겠어요. 마지막 대화 후 {span} 안에 다시 부르면 이어서 기억할게요.")
        return session_id

    def handle_escalation_default(self, text: str) -> bool:
        """'앞으로 오류 나면 클로드 코드 오퍼스로 처리해' -> preset used on every error without asking."""
        cmd = escalation_default_command(text)
        if cmd is None:
            return False
        action, spec = cmd
        if action == "clear":
            set_escalation_defaults(clear=True)
            self.say("알겠어요. 앞으로 오류가 나면 어디로 맡길지 매번 여쭤볼게요.")
        elif action == "set":
            set_escalation_defaults(spec["backend"], spec["model"], spec["permission"])
            d = escalation_defaults()
            if d:
                self.say(f"앞으로 오류가 나면 묻지 않고 {BACKEND_KO[d['backend']]} {MODEL_KO.get(d['model'], d['model'])}"
                         f"에게 {PERMISSION_KO.get(d.get('permission', 'ask'))} 권한으로 맡길게요.")
            else:
                self.say("기본값을 저장하지 못했어요. 공급자와 모델 이름을 다시 말해 주세요.")
        else:
            d = escalation_defaults()
            self.say(f"지금 기본값은 {BACKEND_KO[d['backend']]} {MODEL_KO.get(d['model'], d['model'])}, "
                     f"{PERMISSION_KO.get(d.get('permission', 'ask'))} 권한이에요." if d
                     else "아직 기본값이 없어서 오류가 나면 매번 여쭤봐요.")
        return True

    def handle_speaker(self, text: str) -> bool:
        cmd = speaker_command(text)
        if cmd is None:
            return False
        if cmd == "status":
            if not self.speaker.enrolled:
                self.say("아직 목소리가 등록돼 있지 않아요. 내 목소리 등록해 줘 라고 말하면 등록할게요.")
            else:
                self.say(f"네, 목소리가 등록돼 있어요. 등록한 문장은 {len(self.speaker.user)}개고, 목소리 구별은 "
                         + ("켜져 있어서 TV나 다른 목소리는 걸러 들어요." if CONFIG["speaker_id_enabled"]
                            else "꺼져 있어서 모든 소리를 들어요. 켜 달라고 하면 다시 걸러 들을게요."))
            return True
        if cmd == "reset":
            self.speaker.reset()
            self.say("등록된 목소리를 지웠어요. 이제 다시 모든 목소리를 들어요.")
        elif cmd in ("off", "on"):
            save_settings(speaker_id_enabled=cmd == "on")
            self.say("목소리 구별을 껐어요. 모든 목소리를 들을게요." if cmd == "off" else
                     ("목소리 구별을 켰어요." if self.speaker.enrolled else
                      "목소리 구별을 켰어요. 먼저 내 목소리 등록해 줘 라고 말해 주세요."))
        else:
            self.enroll_voice()
        return True

    def enroll_voice(self) -> None:
        """Read five short lines after Hermes; their voice prints become the user's profile."""
        old_bg = list(self.speaker.bg)                      # background (TV) samples outlive a re-enrollment
        self.old_user = list(self.speaker.user)             # restored if the new recording turns out noisy
        self.speaker.reset()
        self.speaker.bg = old_bg
        self.enrolling = True
        try:
            self._enroll_lines()
        finally:
            self.enrolling = False

    def _enroll_lines(self) -> None:
        self.say("목소리를 등록할게요. 제가 문장을 하나씩 말하면 똑같이 따라 읽어 주세요. 모두 다섯 문장이에요.")
        got = 0
        for line in ENROLL_LINES:
            if self.interrupt.is_set():
                break
            for _try in range(2):
                self.say(line)
                time.sleep(0.9)                             # let the TV echo of the prompt die out first
                audio = self.listen_once(10, max_sec=ENROLL_MAX_SEC)
                problem = self.enroll_problem(audio, line)
                if problem is None and self.speaker.enroll(audio):
                    got += 1
                    save_utterance(audio, line, "enroll")
                    break
                if audio is not None:
                    save_utterance(audio, line, "enroll-rejected")
                self.say(problem or "잘 안 들렸어요. 한 번 더 읽어 주세요.")
        if got >= 3 and self.enrollment_noisy():
            sp = self.speaker
            sp.user = list(self.old_user)                   # keep the previous (clean) voice profile
            sp.save()
            log.warning("speaker: new enrollment too close to the TV/background voices - kept the previous profile")
            self.say("주변 소리가 섞여서 이번 목소리 등록은 텔레비전 소리와 구별이 잘 안 돼요. 그래서 원래 등록을 그대로 둘게요. "
                     "텔레비전을 끄거나 조용할 때 다시 등록해 주세요." if self.old_user else
                     "주변 소리가 섞여서 등록이 잘 안 됐어요. 텔레비전을 끄거나 조용할 때 다시 해 주세요.")
            if not self.old_user:
                sp.reset()
            return
        if got >= 3:
            sp = self.speaker                               # drop old background samples that sound like the new user
            sp.bg = [e for e in sp.bg if sp._sim(e, sp.user) < CONFIG["speaker_min_sim"]]
            seeded = self.speaker.seed_background(APP_DIR / "logs" / "utterances")
            log.info("speaker: %d background phrases seeded from recent recordings", seeded)
            self.speaker.save()
            save_settings(speaker_id_enabled=True)
            log.info("speaker enrolled with %d phrases", got)
            self.say("등록했어요. 이제 텔레비전 소리나 다른 사람 목소리에는 반응하지 않을게요. "
                     "제 목소리를 못 알아들으면 목소리 구별 꺼 줘 라고 하시면 돼요.")
        else:
            self.speaker.reset()
            self.say("목소리를 충분히 듣지 못해서 등록하지 못했어요. 조용할 때 다시 해 볼까요?")

    def enroll_problem(self, audio: np.ndarray | None, line: str) -> str | None:
        """None when this recording is a clean reading of `line`; otherwise what to tell the user.
        (The 23:44 enrollment kept 17-19 s recordings of 4-s sentences: the TV was in the voice print.)"""
        if audio is None:
            return "잘 안 들렸어요. 한 번 더 읽어 주세요."
        cap = getattr(self, "last_capture", None) or {}
        if cap.get("too_long"):
            log.info("enroll: '%s' ran past %ds - background noise kept it open", line, ENROLL_MAX_SEC)
            return "주변 소리가 계속 섞여 들어와요. 조용하게 한 뒤에 한 번 더 읽어 주세요."
        try:
            heard = transcribe(audio)
        except Exception:
            log.exception("enroll: transcription failed")
            return None                                     # can't check the words: judge by the length cap only
        score = difflib.SequenceMatcher(None, norm(heard), norm(line)).ratio()
        log.info("enroll: '%s' heard as '%s' (match %.2f, %.1fs)", line, heard, score, len(audio) / ENGINE_RATE)
        if score < ENROLL_MIN_MATCH:
            return "문장이 잘 안 들렸어요. 한 번 더 또박또박 읽어 주세요."
        return None

    def enrollment_noisy(self) -> bool:
        """True when recordings already known to be other voices (TV) score as 'the user' against the new
        enrollment — the enrollment caught the TV. (The 23:46 enrollment had TV at 0.74 on average.)"""
        sp = self.speaker
        others = list(sp.bg)
        for f in sorted((APP_DIR / "logs" / "utterances").glob("*other-voice*.wav"), key=lambda p: p.stat().st_mtime)[-40:]:
            try:
                with wave.open(str(f)) as w:
                    e = sp.embed(np.frombuffer(w.readframes(w.getnframes()), np.int16))
            except Exception:
                continue
            if e is not None:
                others.append(e)
        if len(others) < 10:
            return False                                    # nothing to compare against yet
        scores = sorted((sp._sim(e, sp.user) for e in others), reverse=True)
        top = scores[9]                                     # 10th highest: a few mislabelled user phrases can't decide
        log.info("speaker: enrollment check - top background similarity %.2f", top)
        return top >= 0.73                                  # (was accept_sim 0.75 - 0.02; accept_sim is 0.92 now)

    def set_voice_model(self, vm: dict | None) -> None:
        save_settings(voice_model=vm)
        log.info("voice model -> %s", voice_model_key())

    def handle_model(self, text: str) -> bool:
        """'모델 뭐 있어?' -> spoken list; '클로드 하이쿠로 바꿔' / '클라우드로' / '로컬로' -> the model of THIS voice
        conversation (sent with each request; Discord etc. keep theirs). '전체/디스코드도 … 바꿔' -> Hermes'
        own /model --global switch, as before."""
        brain = brain_command(text)
        if brain:
            self.awaiting_model = False
            if brain == "cloud":
                vm = dict(CONFIG["cloud_default"])
                self.set_voice_model(vm)
                self.say(f"이제 음성 대화는 클라우드의 {vm['spoken']} 모델로 대답할게요. 디스코드는 그대로예요.")
            else:
                self.set_voice_model(None)
                self.say("이제 음성 대화는 다시 로컬 모델로 대답할게요.")
            return True
        cmd = model_command(text, awaiting=self.awaiting_model)
        self.awaiting_model = False
        if cmd is None:
            return False
        action, arg = cmd
        everywhere = bool(re.search(r"(전체|디스코드|글로벌|모든\s?곳|헤르메스\s?전체|다\s?같이)", text))
        if action in ("list", "report"):
            data = run_switch_model("list", "--json")
            if not data:
                self.say("모델 목록을 가져오지 못했어요. 헤르메스가 켜져 있는지 확인해 주세요.")
                return True
            self.say(f"지금 음성 대화는 {voice_model_spoken()}로 대답하고 있어요." if CONFIG.get("voice_model")
                     else f"지금은 {spoken_model_name(data['current'])} 모델이에요.")
            if action == "list":
                self.say(describe_models(data) + " 바꿀 모델을 말해 주세요.")
                self.awaiting_model = True
            return True
        data = run_switch_model("set", arg, "--json", "--dry-run")      # resolve + validate, nothing changes yet
        if not data:
            self.say("모델을 바꾸지 못했어요. 헤르메스가 켜져 있는지 확인해 주세요.")
            return True
        if data.get("reason") == "ambiguous":
            self.say("어느 걸로 할까요? " + ", ".join(c["spoken"] for c in data["choices"]) + ".")
            self.awaiting_model = True
            return True
        if data.get("reason") == "not_found":
            self.say("그 모델은 헤르메스에 연결돼 있지 않아요. 모델 뭐 있냐고 물어보시면 목록을 알려 드릴게요.")
            return True
        if not everywhere and data.get("provider") and data.get("model"):
            # this voice conversation only: nothing to load, Discord untouched
            if data.get("unchanged") or (data["provider"] == "strata"):
                self.set_voice_model(None)                         # = Hermes' own (local) model
                self.say(f"이제 음성 대화는 {data.get('spoken') or '로컬 모델'}로 대답할게요.")
            else:
                self.set_voice_model({"provider": data["provider"], "model": data["model"],
                                      "spoken": data.get("spoken") or data["model"]})
                cloud = data["provider"] not in _LOCAL_PROVIDERS
                self.say(f"이제 음성 대화는 {data.get('spoken')} 모델로 대답할게요."
                         + (" 클라우드 모델이라 대화 내용이 그 회사 서버로 가요." if cloud else "")
                         + " 디스코드는 그대로예요.")
            return True
        if data.get("unchanged") or not data.get("ok"):
            self.say(data.get("message") or f"이미 {data.get('spoken')} 모델을 쓰고 있어요.")
            return True
        local = data["provider"] in ("strata", "ollama-local")
        self.say(f"{data['spoken']} 모델로 바꿀게요." + (" 로컬 모델을 불러와야 해서 1~2분쯤 걸려요." if local else ""))
        self.set_state(THINKING, "🔄 모델 바꾸는 중…")
        result = run_switch_model("set", arg, "--json", timeout=400)
        self.say((result or {}).get("message") or "모델을 바꾸지 못했어요. 로그를 확인해 주세요.")
        return True

    def handle_voice(self, text: str) -> bool:
        """Voice selection by name, a self-introduction tour, or 'which voice is this?'."""
        cmd = voice_command(text, awaiting_choice=self.awaiting_voice)
        self.awaiting_voice = False
        if cmd is None:
            return False
        action, arg = cmd
        if action == "report":
            self.say(f"지금은 {voice_name(*current_voice())} 목소리예요.")
        elif action == "set":
            engine, voice_id = VOICES[arg]
            save_settings(tts_engine=engine, **({"supertonic_voice": voice_id} if engine == "supertonic"
                                                else {"tts_voice": voice_id}))
            _speech_cache.clear()                                 # greetings re-render in the new voice
            threading.Thread(target=warm_prompts, daemon=True).start()
            log.info("voice -> %s (%s/%s)", arg, engine, voice_id)
            self.say(f"좋아요. 이제부터 {arg} 목소리로 말할게요.")
        else:                                                     # tour: every voice introduces itself
            names = [n for n in VOICES if arg == "all" or VOICE_GENDER[n] == arg]
            self.say("목소리들이 한 명씩 자기소개를 할게요. 마음에 들면 중간에 이름을 말해도 돼요.")
            self.barge_ok = True                                  # "유나!" mid-tour picks her
            for n in names:
                if self.interrupt.is_set() or self.barge_text is not None or not self.text_q.empty():
                    break
                intro = f"안녕하세요, 저는 {n}{'이에요' if has_batchim(n) else '예요'}."
                self.set_state(SPEAKING)
                self.show(n, intro)
                self.remember_spoken(intro)
                try:
                    self.play(synthesize(intro, VOICES[n]))
                except Exception:
                    log.exception("voice tour: %s failed", n)
                time.sleep(0.25)
            self.barge_ok = False
            self.interrupt.clear()
            self.say("마음에 드는 목소리 이름을 말해 주세요.")   # skipped if the user is already talking
            self.awaiting_voice = True
        return True

    def handle_volume(self, text: str) -> bool:
        """Assistant-voice volume commands are handled here, not by Hermes."""
        cmd = volume_command(text, in_context=time.time() - self.last_volume_at < 60)
        if cmd is None:
            return False
        self.last_volume_at = time.time()
        action, value = cmd
        mixed = len(norm(text)) > 24          # "화면 복구하고 볼륨 60%로…": other requests ride along
        if action == "set":
            new = round(min(VOL_MAX, max(VOL_MIN, value)), 2)
            edge = " 이게 최대예요." if new >= VOL_MAX and value > VOL_MAX else \
                   " 이게 최소예요." if new <= VOL_MIN and value < VOL_MIN else ""
            save_settings(tts_volume=new)
            log.info("tts volume -> %.2f (%s)%s", new, text, " [mixed: forwarded]" if mixed else "")
            if mixed:                         # Hermes still gets the rest, told not to touch the system
                self.turn_note = (f"[음성 앱 메모: 목소리(TTS) 볼륨은 앱이 이미 {round(new * 100)}%로 맞췄다. "
                                  "그 부분은 다시 처리하지 말고, 사용자가 따로 요청한 나머지만 처리하라.]")
                return False
            self.say(f"목소리 볼륨을 {round(new * 100)}퍼센트로 맞췄어요.{edge}")
        else:
            if mixed:
                return False
            self.say(f"지금 목소리 볼륨은 {round(CONFIG['tts_volume'] * 100)}퍼센트예요.")
        return True

    def reload_learning(self) -> None:
        """After the nightly self-improvement (or its rollback): the voice profile it may have changed. Fix rules
        (learned_fixes) and config.json thresholds are picked up on their own when the files change."""
        self.speaker = SpeakerID()
        log.info("voice profile reloaded after self-improve (%d enrolled, %d learned, %d background)",
                 len(self.speaker.user), len(self.speaker.user_auto), len(self.speaker.bg))

    def announce(self, line: str) -> None:
        """A reminder going off: chime + the sentence, whether or not a conversation is running."""
        self.show("Hermes", "⏰ " + line)
        self.remember_spoken(line)
        try:
            self.play(CHIME)
            self.play(cached_speech(line))
        except Exception:
            log.exception("announce failed")

    def say(self, text: str) -> None:
        if self.barge_text is not None or not self.text_q.empty():
            return                                   # the user just interrupted: answer them, don't talk over
        self.set_state(SPEAKING)
        self.show("Hermes", text)
        self.remember_spoken(text)
        prev, self.barge_ok = self.barge_ok, True
        try:
            self.play(cached_speech(text))
        except Exception:
            log.exception("TTS failed")
        finally:
            self.barge_ok = prev

    def remember_spoken(self, text: str) -> None:
        self.last_spoken = (self.last_spoken + " " + text)[-600:]
        now = time.time()
        self.spoken_log = [(t, s) for t, s in getattr(self, "spoken_log", []) if now - t < 90] + [(now, text)]

    def recent_spoken(self) -> str:
        """Everything we said in the last 90 s (fillers included): what an echo can be made of."""
        now = time.time()
        return " ".join(s for t, s in getattr(self, "spoken_log", []) if now - t < 90)

    # ── one turn: stream Hermes' reply and speak it sentence by sentence ──
    def run_tiered(self, request: str, session_id: str, tier: int = 0) -> str:
        """One request through the step-up ladder: the voice model first; on [STEP_UP] or a failure the same
        request goes to the next model (its own conversation '<id>-sonnet' etc., told what happened)."""
        ladder = model_ladder()
        if not ladder:
            return self.run_turn(request, session_id)
        tier = min(tier, len(ladder) - 1)
        base_note, reason = self.turn_note, ""
        window = float(CONFIG.get("guide_pending_minutes", 60)) * 60
        if (any(x.get("guides") for x in ladder) and guide_solved(request)
                and time.time() - getattr(self, "last_pc_trouble_at", 0) < window):   # 최근에 PC 문제를 말했을 때만
            # '됐어' 직후: ask_claude로 받은 가이드가 아직 결과 없이 남아 있으면 앱이 직접 '됐다'로 저장한다
            try:
                p = json.loads(guide_cli("--pending", str(CONFIG.get("guide_pending_minutes", 60))) or "{}")
            except json.JSONDecodeError:
                p = {}
            if p.get("name"):
                out = guide_cli("--result", p["name"], "1", f"사용자: {request.split('[')[0].strip()[:80]}")
                log.info("guide %s marked worked: %s", p["name"], out)
                base_note = (base_note + " " + CONFIG["guide_done_note"].format(name=p["name"])).strip()
        while True:
            m, top = ladder[tier], tier == len(ladder) - 1
            self.model_override = m if tier else None          # tier 0 = the voice model itself
            self.can_step_up = not top
            self.step_up_requested = self.turn_failed = False
            note = base_note
            if reason:
                note = (note + " " + f"[음성 앱 메모: 이 요청은 더 가벼운 모델이 {reason}. 지금까지 대화의 마지막 요청은 "
                                     f"'{self.last_request[:150]}', 그 답은 '{self.last_answer[:200]}'였다. 네가 끝까지 "
                                     "처리해라.]").strip()
            # Fixed per-rung rules go in the system message (Hermes layers it on its own prompt at call time and
            # never stores it). In the user turn they were saved into the history on every turn: 4-5 KB per turn
            # that filled the 9B's 32k context and forced a 2-minute compaction (2026-11-21 20:20-20:43).
            fixed = [] if top else [CONFIG["step_up_rule"]]
            if us_market_request(request):
                note = (note + " " + CONFIG["market_hint"].format(cmd=market_cmd())).strip()
                log.info("market hint added for: %s", request[:60])
            recent_pc = time.time() - getattr(self, "last_pc_trouble_at", 0) < window
            if m.get("guides") and recent_pc and guide_failed(request):   # '소리가 아직 안 나와'도 여기(짧은 말만)
                note = (note + " " + CONFIG["guide_retry_note"]).strip()   # 해 본 가이드가 안 통함 → 새 가이드
                log.info("guide retry hint for: %s", request[:60])
            elif m.get("guides") and CONFIG.get("task_guides", True) and (found := task_guides(request)):
                for name, body in found:                   # 미리 써 둔 정답 가이드: 찾을 필요 없이 통째로 붙인다
                    note = (note + "\n" + CONFIG["task_guide_note"].format(name=name, body=body)).strip()
                if pc_trouble(request):
                    self.last_pc_trouble_at = time.time()
                log.info("task guide %s for: %s", ", ".join(n for n, _ in found), request[:60])
            elif m.get("guides") and pc_trouble(request):   # PC 문제: 이 요청에만 '가이드 먼저' + 지금 있는 가이드 목록
                note = (note + " " + CONFIG["guide_hint"].format(guides=guide_list())).strip()
                self.last_pc_trouble_at = time.time()
                log.info("guide hint added for: %s", request[:60])
            if m.get("note_file"):               # a rung's own behaviour note (the local 9B conductor's coach note)
                try:
                    fixed.append(pc.shared_path(m["note_file"]).read_text(encoding="utf-8").strip())
                except OSError as e:
                    log.warning("rung note %s not read: %s", m["note_file"], e)
            self.turn_note, self.rung_system = note, "\n\n".join(fixed)
            sid = session_id if tier == 0 else f"{session_id}-{m.get('tag') or tier}"
            log.info("model tier %d (%s) for: %s", tier, m["model"], request[:80])
            try:
                answer = self.run_turn(request, sid)
            finally:
                self.model_override, self.can_step_up, self.rung_system = None, False, ""
            stepped = self.step_up_requested or self.turn_failed
            if stepped and not top and not self.interrupt.is_set() and not self.detached:
                reason = "어렵다고 넘겼다" if self.step_up_requested else "처리하다 실패했다"
                tier += 1
                log.warning("step up -> %s (%s): %s", ladder[tier]["model"], reason, request[:80])
                self.say(f"조금 어려운 일이라 {ladder[tier]['spoken']}에게 넘길게요.")
                continue
            self.last_tier = tier
            if tier and answer:                         # the voice model should know what was done above it
                self.turn_note = (f"[음성 앱 메모: 바로 앞 요청 '{request[:150]}'은 {m['spoken']}이(가) 처리했고, 답은 "
                                  f"'{answer[:250]}'였다.]")
            return answer

    def run_turn(self, text: str, session_id: str) -> None:
        self.set_state(THINKING)
        t0 = time.time()
        sentences: queue.Queue = queue.Queue()
        pcm_q: queue.Queue = queue.Queue(maxsize=3)
        first_audio = {"t": None}
        # progress lines: "last" = when something was last spoken/queued; generic fillers fill silences
        stages = {"first_text": None, "first_answer_audio": None, "tools": [], "tts": 0.0}   # -> logs/turns.jsonl
        voice = {"last": t0, "fillers": 0, "answering": False, "tools": set(), "prev": "", "filler_lines": set(),
                 "spoken_n": 0, "tool_calls": 0, "progress": t0, "noticed": False}
        self.stalled = False
        self.turn_ctx = {"request": text, "said": []}      # where we were if the user cuts in
        turn_done = threading.Event()
        # each sentence is checked before it is spoken (answer_guard.py): narration dropped, 해요체, Celsius, and
        # after a web search a sentence with a number no tool result has is dropped
        guard = answer_guard.Guard(HERMES_HOME / "state.db", session_id, text, log) \
            if CONFIG.get("answer_guard", True) else None

        def busy() -> bool:
            return not sentences.empty() or not pcm_q.empty() or self.play_lock.locked()

        self.more = []                       # sentences beyond the spoken limit: '계속' reads them

        def speak_or_hold(s: str) -> None:
            if "STEP_UP" in s:                   # the model hands the job up: not for the user's ears
                self.step_up_requested = True
                return
            if _PLAN_TALK.search(s):             # Hermes thinking out loud: never read to the user
                log.info("not spoken (Hermes' own plan): %s", s[:120])
                return
            if guard is not None:
                s = guard.check(s)
                if not s:
                    return
            if voice["spoken_n"] < spoken_limit() and not self.more:
                voice["spoken_n"] += 1
                if self.turn_ctx is not None:
                    self.turn_ctx.setdefault("queued", []).append(s)   # resume after a cut-in works from this list
                sentences.put(s)
            else:
                self.more.append(s)

        def queue_filler(line: str) -> None:
            voice["filler_lines"].add(line)
            voice.update(last=time.time(), prev=line)
            voice["fillers"] += 1
            log.info("filler: %s", line)
            sentences.put(line)

        def filler_ticker():
            while not turn_done.wait(0.5):
                now = time.time()
                # a running tool (search, escalation wait) may be quiet for minutes: allow it 5x longer
                limit = CONFIG["turn_stall_sec"] * (5 if voice.get("in_tool") else 1)
                if not voice.get("paused") and not self.interrupt.is_set() and now - voice["progress"] > limit:
                    log.warning("Hermes stalled: nothing for %.0fs (turn %.0fs) - giving up on this turn",
                                now - voice["progress"], now - t0)
                    self.stalled = True
                    self.barge_in()                  # drop the stream; the session loop retries fresh
                    return
                if not CONFIG["fillers_enabled"] or self.interrupt.is_set() or busy() or voice.get("paused") \
                        or self.barge_judging or voice["noticed"]:
                    continue
                silence = now - voice["last"]
                due = CONFIG["filler_every_sec"] if (voice["fillers"] or voice["answering"]) \
                    else CONFIG["filler_first_sec"]
                if silence < max(due, CONFIG["filler_min_gap_sec"] if voice["fillers"] else 0):
                    continue
                if voice["fillers"] >= CONFIG["filler_max"]:      # said enough: one notice, then quiet
                    voice["noticed"] = True
                    queue_filler(CONFIG["filler_long_notice"])
                    continue
                if now - t0 > 60 and not any(f in voice["prev"] for f in CONFIG["fillers_long"]):
                    pool = CONFIG["fillers_long"]
                else:
                    pool = CONFIG["fillers_more"] if voice["fillers"] else CONFIG["fillers_first"]
                queue_filler(random.choice([p for p in pool if p != voice["prev"]] or pool))

        def tts_worker():
            while (s := sentences.get()) is not None:
                if self.interrupt.is_set():
                    continue
                self.remember_spoken(s)
                try:
                    tt = time.time()
                    pcm = cached_speech(s)
                    stages["tts"] += time.time() - tt
                    pcm_q.put((s, pcm))
                except Exception:
                    log.exception("TTS failed for: %s", s)
            pcm_q.put(None)

        def player():
            while (item := pcm_q.get()) is not None:
                s, pcm = item
                if self.interrupt.is_set():
                    continue
                if first_audio["t"] is None:
                    first_audio["t"] = time.time() - t0
                if stages["first_answer_audio"] is None and s not in voice["filler_lines"]:
                    stages["first_answer_audio"] = time.time() - t0       # the real answer, not '확인해 볼게요'

                if not self.barge_judging:
                    self.set_state(SPEAKING)
                spoken = s not in voice["filler_lines"]
                if spoken:
                    self.turn_ctx["said"].append(s)
                    self.turn_ctx["started"] = self.turn_ctx.get("started", 0) + 1
                if not self.play(pcm) and spoken and self.turn_ctx:
                    # cut in mid-sentence: it counts as heard only up to where the user stopped listening
                    heard, rest = cut_heard(s, getattr(self, "play_frac", 1.0))
                    if heard:
                        self.turn_ctx["said"][-1] = heard
                        self.turn_ctx["unheard"] = rest
                    else:
                        self.turn_ctx["said"].pop()
                        self.turn_ctx["started"] -= 1
                    log.info("cut in mid-sentence: heard %r | not heard %r", heard[-40:], rest[:40])
                voice["last"] = time.time()
                if sentences.empty() and pcm_q.empty():
                    self.set_state(THINKING)

        workers = [threading.Thread(target=tts_worker, daemon=True),
                   threading.Thread(target=player, daemon=True)]
        for w in workers:
            w.start()
        ticker = threading.Thread(target=filler_ticker, daemon=True)
        ticker.start()
        answer, pending = [], ""
        error_reply = False                  # gateway error text ("❌ …"): explain it instead of reading it
        self.barge_ok = True                 # from here on the user may talk over us (thinking or speaking)
        head = {"buf": "", "done": not CONFIG.get("hermes_tidy_line")}
        tail = {"on": False, "buf": ""}          # the closing '정리: …' line (the rule asks for it LAST)

        def take_tidy(piece: str, final: bool = False) -> str:
            """Peel '정리: …' off the start of the answer: it goes to the chat as the user's line, never spoken.
            Returns the rest of the answer (empty while the first line is still arriving)."""
            if head["done"]:
                return piece
            head["buf"] += piece
            b = head["buf"].lstrip()
            marker = "정리:"
            if not (b.startswith(marker) or marker.startswith(b)):
                head["done"] = True                  # no tidy line this time: it is all answer
                return head["buf"]
            if "\n" not in b and len(b) < 400 and not final:
                return ""                            # first line still coming
            head["done"] = True
            if not b.startswith(marker):              # ended as '정리' / '정' without the colon: that was a (broken)
                return head["buf"]                    # answer - keep it so the degenerate-reply retry still sees it
            line, _, rest = b.partition("\n")
            tidy = line[len(marker):].strip().strip("'\"“”")
            if tidy and not self.keep_rule_line:     # the app's own '아니/말고' fix beats a merged rewrite
                log.info("tidy line from Hermes: %s", tidy)
                self.ui_q.put(("edit_line", "나", tidy))
            return rest.lstrip("\n")

        job = self.start_job(text, session_id)

        def events():
            """The job's stream, plus the moment to hand it to the background (no answer yet after
            background_after_sec, or the user started a new request)."""
            while True:
                try:
                    item = job.q.get(timeout=0.2)
                except queue.Empty:
                    if self.interrupt.is_set() and not job.finished:
                        raise Cancelled
                    # one background job at most: the local model answers one request at a time, and three at once
                    # (04:30: a real '날씨 알려줘' plus two TV lines) all stalled until they were dropped
                    room = not any(j.background and not j.finished for j in self.jobs if j is not job)
                    if room and not job.finished and not voice["answering"] and not voice.get("paused") and \
                            (self.detach_request or time.time() - t0 > CONFIG["background_after_sec"]):
                        raise Detached
                    if self.detach_request and not room:   # no room for another: the new request replaces this
                        self.detach_request = False
                        log.info("new request while working, and a background job is already running: replacing")
                        self.barge_in()
                    continue
                if item is None:
                    if job.cancelled:
                        raise Cancelled
                    if job.error is not None:
                        raise job.error
                    return
                yield item

        try:
            for kind, payload in events():
                voice["progress"] = time.time()
                voice["in_tool"] = kind == "tool"
                if stages["tools"] and stages["tools"][-1]["sec"] is None:     # the last tool ended here
                    stages["tools"][-1]["sec"] = round(time.time() - t0 - stages["tools"][-1]["at"], 1)
                if kind == "tool":
                    stages["tools"].append({"tool": str(payload.get("tool") or payload.get("name") or "?")[:40],
                                            "at": round(time.time() - t0, 1), "sec": None})
                elif kind == "text" and stages["first_text"] is None:
                    stages["first_text"] = time.time() - t0
                if kind == "text":
                    payload = take_tidy(payload)
                    if not payload:
                        continue
                    if tail["on"]:                           # past the closing '정리:' line: chat only
                        tail["buf"] += payload
                        continue
                    k = (pending + payload).find(TIDY_MARK)
                    if k >= 0 and CONFIG.get("hermes_tidy_line"):
                        combined = pending + payload
                        tail.update(on=True, buf=combined[k + len(TIDY_MARK):])
                        answer.append(combined[:k][len(pending):] if k >= len(pending) else "")
                        done, pending = pop_sentences(combined[:k])
                        for s in done:
                            voice["answering"] = True
                            voice["last"] = time.time()
                            speak_or_hold(s)
                        continue
                    answer.append(payload)
                    if len(answer) == 1 and _ERRORISH.match(payload):
                        error_reply = True
                    if error_reply:
                        continue
                    done, pending = pop_sentences(pending + payload)
                    for s in done:
                        voice["answering"] = True
                        voice["last"] = time.time()
                        speak_or_hold(s)
                elif kind == "tool":                                  # "지도에서 찾아볼게요." once per kind
                    voice["tool_calls"] += 1
                    if guard is not None and re.search(r"web_(search|extract)|browser", str(payload.get("tool", ""))):
                        guard.web_used()
                    if CONFIG.get("hermes_tidy_line"):                # the text after a tool is a new message:
                        head.update(buf="", done=False)               # it may start with '정리:' again
                    line = tool_filler(payload) if CONFIG["fillers_enabled"] else None
                    if line and line not in voice["tools"] and not busy() and not self.interrupt.is_set():
                        voice["tools"].add(line)
                        queue_filler(line)
                elif kind == "approval":
                    voice["paused"] = True                            # no fillers while the user answers
                    self.handle_approval(payload, sentences, pcm_q)
                    voice.update(paused=False, last=time.time(), progress=time.time())
            rest = take_tidy("", final=True)                   # the answer was only a (short) first line
            if rest and not error_reply:
                answer.append(rest)
                pending += rest
            if tail["on"]:
                tidy = (tail["buf"].strip().splitlines() or [""])[0].strip().strip("'\"“”")
                if tidy and not self.keep_rule_line:
                    log.info("tidy line from Hermes: %s", tidy)
                    self.ui_q.put(("edit_line", "나", tidy))
            pending = re.sub(r"\n\s*정리?\s*$", "", pending)    # a cut-off start of the closing line: never spoken
        except Detached:
            # keep the request running and go back to listening; the panel shows it, the answer comes later
            new_request = self.detach_request
            self.detach_request = False
            job.background = True
            if self.http_resp is job.resp:
                self.http_resp = None                       # a barge-in must not cut the background job
            self.detached = True
            log.info("turn moved to the background after %.0fs (%s): %s", time.time() - t0,
                     "new request" if new_request else "no answer yet", text[:80])
            while True:                                     # drop queued fillers; say the notice instead
                try:
                    sentences.get_nowait()
                except queue.Empty:
                    break
            if not new_request:
                sentences.put(CONFIG["background_notice"])
            if job.finished and not job.cancelled:          # it ended in that very moment: announce it
                if job not in self.jobs:
                    self.jobs.append(job)
                self.job_q.put(JobEvent("done", job))
            answer, pending = [], ""
        except Cancelled:
            job.cancelled = True
            log.info("turn interrupted by user")
        except Exception as exc:
            if self.interrupt.is_set():                # the user cut in: not a failure, nothing to explain
                log.info("turn interrupted by user (%s)", type(exc).__name__)
                answer, pending = [], ""
                return ""
            log.exception("Hermes request failed")
            game = running_game()
            if game:                                  # not a fault: the game watcher freed the GPU for a game
                sentences.put(game_pause_message(game))
                self.end_after_turn = True
                answer, pending = [], ""
            elif getattr(self, "can_step_up", False):  # a stronger model is next: let it try before explaining
                self.turn_failed = True
                answer, pending = [], ""
            else:
                offer = self.offer_escalation(text, exc)
                sentences.put(explain_error(exc))
                sentences.put(offer)
                answer, pending = [offer], ""
        finally:
            turn_done.set()                                         # no fillers after the reply is complete
            if error_reply and not self.interrupt.is_set():
                raw = "".join(answer)
                game = running_game()
                if game:
                    sentences.put(game_pause_message(game))
                    self.end_after_turn = True
                    answer, pending = [], ""
                elif getattr(self, "can_step_up", False):
                    log.warning("error reply, handing up: %s", raw[:200])
                    self.turn_failed = True
                    answer, pending = [], ""
                else:
                    offer = self.offer_escalation(text, raw)
                    sentences.put(explain_error(raw))
                    sentences.put(offer)
                    answer, pending = [offer], ""
            # no tidy-line bits; a lone '정' (no newline before it) stays, so the degenerate-reply retry sees it
            answer = [re.sub(r"\n\s*정리?\s*$", "", cut_tool_markup("".join(answer)).split(TIDY_MARK)[0])]
            if "STEP_UP" in answer[0]:                   # handed up (possibly without a sentence end): say nothing
                log.info("model handed the job up: %r", answer[0][:80])
                self.step_up_requested = True
                answer, pending = [""], ""
            reply = norm("".join(answer))
            # also '700' / '죄송합니다. 700' (17:51): an apology or 'yes' around a fragment is still a fragment
            core = norm(re.sub(r"(죄송합니다|죄송해요|네|알겠습니다|알겠어요)[.,!]?", "", "".join(answer)))
            if not self.interrupt.is_set() and not error_reply and 0 < len(reply) and \
                    (len(reply) <= 2 or len(core) <= 4):
                # '메', '네' and stop: the model is copying cut-off one-word replies left in this conversation's
                # history (from interruptions). Don't say it; the session loop retries in a fresh conversation.
                log.warning("degenerate reply %r to %r", "".join(answer), text[:60])
                self.degenerate = True
                pending = ""
            if not self.interrupt.is_set():
                for s in pop_sentences(pending, final=True)[0]:
                    speak_or_hold(s)
                if self.more:
                    sentences.put(CONFIG["more_prompt"])
            sentences.put(None)
            for w in workers:
                w.join()
            self.barge_ok = False
            full = "".join(answer).strip()
            # cut off mid-answer: keep the rest, so '티비 소리야' can bring it back (19:33 news cut by TV, then left)
            # kept across the short reply to the misheard line itself ('메모장을 열까요?'), which may also be cut off
            old = getattr(self, "resume", None)
            fresh = bool(old) and time.time() - old["t"] < 90
            resumable, self.resume_ok = getattr(self, "resume_ok", False), False
            if resumable and self.interrupt.is_set() and full and self.turn_ctx:
                n_said = len(self.turn_ctx["said"])
                queued = self.turn_ctx.get("queued")
                if queued:                                  # what was really queued (after the guard), from the cut
                    rest = self.turn_ctx.get("unheard")
                    unsaid = ([rest] if rest else []) + queued[self.turn_ctx.get("started", n_said):]
                else:
                    unsaid = [s for s in re.split(r"(?<=[.?!])\s+", drop_plan_talk(speakable(full))) if s.strip()][n_said:]
                if n_said and unsaid and (not fresh or n_said >= 2):
                    self.resume = {"t": time.time(), "unsaid": unsaid}
            self.turn_ctx = None
            # '크롬을 켜드릴게요.' and the turn ends without any tool: an announcement, not an action
            self.promised_only = bool(not self.interrupt.is_set() and not error_reply and voice["tool_calls"] == 0
                                      and ((is_promise(full) and is_action_request(text)) or ends_with_promise(full)))
            if full and not self.degenerate:              # a broken '정' is retried, not shown
                shown = drop_plan_talk(speakable(full))
                if shown:
                    self.show("Hermes", shown)
            log.info("turn: first audio %.1fs, total %.1fs, %d chars | %s",
                     first_audio["t"] or -1, time.time() - t0, len(full), speakable(full)[:200])
            self.record_turn(text, session_id, t0, stages, first_audio["t"], full)
        return full

    def record_turn(self, text: str, session_id: str, t0: float, stages: dict, first_audio, full: str) -> None:
        """One line per turn in logs/turns.jsonl: where the time went (2026-11-22). The old log only had 'first
        audio', which is the filler line ('확인해 볼게요', always ~4 s), not the answer."""
        try:
            for t in stages["tools"]:
                if t["sec"] is None:
                    t["sec"] = round(time.time() - t0 - t["at"], 1)
            vm = getattr(self, "model_override", None) or CONFIG.get("voice_model") or {}
            row = {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)), "session": session_id[-12:],
                   "model": vm.get("tag") or vm.get("model") or "hermes", "request": text.split("[")[0].strip()[:120],
                   "asr": (getattr(self, "last_asr", None) or (None,))[0], "refine": getattr(self, "last_refine", None),
                   "first_text": round(stages["first_text"], 1) if stages["first_text"] is not None else None,
                   "first_answer_audio": round(stages["first_answer_audio"], 1)
                   if stages["first_answer_audio"] is not None else None,
                   "first_audio": round(first_audio, 1) if first_audio is not None else None,
                   "total": round(time.time() - t0, 1), "tools": stages["tools"],
                   "tool_sec": round(sum(t["sec"] or 0 for t in stages["tools"]), 1), "tts": round(stages["tts"], 1),
                   "chars": len(full), "interrupted": self.interrupt.is_set(), "background": bool(self.detached)}
            self.last_asr, self.last_refine = None, None
            with (APP_DIR / "logs" / ("turns.jsonl" if _LIVE else "turns-test.jsonl")).open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            log.exception("turn record failed")

    def offer_escalation(self, request: str, error: object) -> str:
        """After explaining an error: with a preset (tray › 에러 해결 기본값) announce the hand-over and queue it
        automatically; otherwise ask which backend/model. Either way Hermes runs escalate-to-coder with
        the error attached to the next message."""
        raw = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
        context = f"[음성 앱 메모: 직전 요청 '{request[:200]}' 처리 중 오류가 났다 — {raw[:400]}. "
        preset = escalation_defaults()
        if preset:
            b, m, p = preset["backend"], preset["model"], preset.get("permission", "ask")
            self.turn_note = (context + f"사용자가 미리 정한 기본값으로 지금 바로 escalate-to-coder 스킬을 써서 넘겨라: "
                              f"--backend {b} --model {m} --permission {p}. 백엔드·모델·권한은 묻지 마라.]")
            self.auto_escalate = True
            return f"오류가 나서 {BACKEND_KO.get(b, b)} {MODEL_KO.get(m, m)}에게 수정을 요청할게요."
        self.turn_note = (context + "사용자가 상위 모델에 맡기라고 하면 escalate-to-coder 스킬로 넘겨라: 사용자 답에서 "
                          "백엔드·모델·권한을 읽고 빠진 것만 짧게 물어봐라. 맡기지 말라고 하면 넘기지 마라.]")
        return CONFIG["escalation_offer"]

    def run_quick(self, quick: tuple[str, str], request: str) -> bool:
        """Open/close an app directly (no Hermes round trip). False = not handled here: send it to Hermes
        (e.g. the app was not found and Hermes should pick the similar-sounding one)."""
        mode, name = quick
        if mode == "playpause":                          # the browser's video: the media key, no helper needed
            press_media_play_pause()
            log.info("quick play/pause (media key)")
            self.say("재생 버튼을 눌렀어요.")
            return True
        if mode in ("latest", "shorts", "channel") and (_DEICTIC.match(name) or _NOT_A_NAME.search(name)):
            # '여기서 최신 동영상 틀어줘' / '치카월드 동영상이 없어 최근 동영상 틀어보라고' (19:06-19:07): the channel
            # just opened, not a channel called '여기서' (and not 로맨툰's video for '…동영상이 없어')
            if not self.last_channel:
                return False
            log.info("quick %s: '%s' means the last channel '%s'", mode, name, self.last_channel)
            name = self.last_channel
        self.set_state(THINKING)
        t = time.time()
        try:
            ok, out = run_pc_helper(mode, name)
        except Exception:
            log.exception("quick %s %s failed", mode, name)
            return False
        log.info("quick %s '%s' (%.1fs, ok=%s): %s", mode, name, time.time() - t, ok, out[:200])
        if not ok:
            self.turn_note = (self.turn_note + " " + f"[음성 앱 메모: 앱이 먼저 pc_helper -Mode {mode} -Name \"{name}\"을 "
                              f"실행했는데 이렇게 나왔다: {out[:300]}]").strip()
            return False
        if mode in ("latest", "shorts", "channel"):
            self.last_channel = name
        if mode == "games":
            reply = speak_game_list(out)
        else:
            reply = speakable(out.splitlines()[-1] if out else "") or ("열었어요." if mode == "open" else "닫았어요.")
        self.say(reply)
        self.show("Hermes", reply)
        # Hermes' conversation should know it happened (it never saw this turn)
        self.turn_note = (self.turn_note + " " + f"[음성 앱 메모: 직전에 사용자가 '{request[:80]}'라고 해서 앱이 직접 "
                          f"처리했다: {out[:200]}]").strip()
        return True

    def stream_reply(self, text: str, session_id: str, job: Job | None = None):
        note, self.turn_note = self.turn_note, ""
        days = "월화수목금토일"
        now = time.localtime()
        clock = time.strftime(f"%Y-%m-%d ({days[now.tm_wday]}) %H:%M", now)
        content = f"{text}\n\n{note}" if note else text
        # Everything fixed lives in the system message: Hermes adds it to its own prompt on each call without
        # storing it, so the history only grows by what was actually said and the cached prefix stays the same
        system = "\n\n".join(x for x in (CONFIG["system_prompt"], CONFIG["spoken_style"],
                                           CONFIG["tidy_line_rule"] if CONFIG.get("hermes_tidy_line") else "",
                                           getattr(self, "rung_system", "")) if x)
        body = {"model": "hermes-agent", "stream": True,
                "messages": [{"role": "system", "content": system},
                             # the clock goes at the END of the user turn: the cached prompt prefix stays intact
                             {"role": "user", "content": f"{content}\n\n[현재 시각: {clock}]"}],
                "model_options": {"reasoning": {"enabled": False}}}
        vm = getattr(self, "model_override", None) or CONFIG.get("voice_model")   # step-up picks a higher one
        if vm and vm.get("provider") and vm.get("model"):     # this conversation only: Hermes honours an
            body.update(provider=vm["provider"], model=vm["model"])   # explicit provider+model per request
        req = urllib.request.Request(CONFIG["api_url"], data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
            "X-Hermes-Session-Id": session_id})
        resp = urllib.request.urlopen(req, timeout=600)
        if job is not None:
            job.resp = resp
        if job is None or not job.background:
            self.http_resp = resp                        # barge-in closes the FOREGROUND request only

        def cancelled() -> bool:
            if job is not None and job.cancelled:
                return True
            return (job is None or not job.background) and self.interrupt.is_set()

        event = None
        try:
            for raw in resp:
                if cancelled():
                    raise Cancelled
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    event = None
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                payload = json.loads(data)
                if event == "approval.request":
                    yield "approval", payload
                elif event == "hermes.tool.progress" and payload.get("status") == "running":
                    yield "tool", payload
                elif event is None and payload.get("choices"):
                    piece = payload["choices"][0].get("delta", {}).get("content")
                    if piece:
                        yield "text", piece
        except Exception as exc:
            # closing the response from another thread (barge-in) surfaces as OSError, ValueError or even
            # AttributeError ('NoneType' has no 'peek') inside http.client: all of them mean "we cancelled"
            if cancelled():
                raise Cancelled from exc
            raise
        finally:
            if self.http_resp is resp:
                self.http_resp = None
            try:
                resp.close()
            except Exception:
                pass

    # ── jobs: a Hermes request streamed by its own thread (foreground or background) ──
    def start_job(self, text: str, session_id: str) -> Job:
        job = Job(text, session_id)
        self.jobs.append(job)
        threading.Thread(target=self.job_reader, args=(job,), daemon=True, name=f"job-{job.id}").start()
        return job

    def job_reader(self, job: Job) -> None:
        """Reads the stream into job.q (foreground) or straight into job.text (background)."""
        try:
            for kind, payload in self.stream_reply(job.request, job.session_id, job):
                if kind == "text":
                    job.text += payload
                    job.touch("✍️ 답 쓰는 중")
                elif kind == "tool":
                    job.tool_calls += 1
                    job.touch(job.tool_status(payload))
                elif kind == "approval":
                    job.touch("⏸ 승인 대기 — 대답해 주세요")
                    if job.background:                   # nobody is consuming job.q: ask in the session loop
                        self.job_q.put(JobEvent("approval", job, payload))
                        continue
                if not job.background:
                    job.q.put((kind, payload))
        except Cancelled:
            job.cancelled = True
        except Exception as exc:
            if not job.cancelled:
                job.error = exc
                log.exception("Hermes request failed (job %s)", job.id)
        finally:
            job.finished = True
            job.touch("✅ 답 준비됨" if job.text and not job.error and not job.cancelled else None)
            job.q.put(None)                              # end of stream for the foreground consumer
            if job.background and not job.cancelled:
                self.job_q.put(JobEvent("done", job))
                if self.state == IDLE:                   # the conversation already ended: call back to tell
                    log.info("background job %s finished while idle: starting a conversation to report", job.id)
                    self.start_session()
            elif job.cancelled or not job.background:
                self.drop_job(job)

    def handle_strata(self, action: str) -> None:
        log.info("strata by voice: %s", action)
        if action == "status":
            out = strata_control("status", timeout=30)
            on, manual = "running=yes" in out, "mode=manual" in out
            self.say(("스트라타는 지금 켜져 있어요." if on else "스트라타는 지금 꺼져 있어요.")
                     + (" 직접 켜고 끄는 모드예요." if manual else " 게임에 따라 자동으로 켜고 끄는 모드예요."))
            return
        if action == "auto":
            strata_control("auto", timeout=30)
            self.say("이제 스트라타는 다시 자동으로 켜고 꺼요. 게임을 하면 꺼지고, 게임이 끝나면 켜져요.")
            return
        if action == "on":
            if strata_running():
                self.say("스트라타는 이미 켜져 있어요.")
                return
            self.say("스트라타를 켤게요. 모델을 올리는 데 1분쯤 걸려요.")
            threading.Thread(target=strata_control, args=("on",), daemon=True).start()
            return
        if not strata_running():
            strata_control("manual", timeout=30)
            self.say("스트라타는 이미 꺼져 있어요. 직접 켜기 전까지 꺼진 채로 둘게요.")
            return
        out = strata_control("off")
        self.say("스트라타를 껐어요. 직접 켜기 전까지 자동으로 켜지지 않아요." if "stopped" in out
                 else "스트라타를 끄지 못했어요. 로그를 확인해 볼게요.")

    def handle_job_event(self, ev: JobEvent) -> None:
        """A background request needs an approval, or finished: say so naturally and give the answer."""
        job = ev.job
        if ev.kind == "gave_up":
            self.say(f"아까 '{short_request(job.label)}' 작업은 너무 오래 진행이 없어서 그만뒀어요. 필요하면 다시 말해 주세요.")
            return
        if ev.kind == "approval":
            self.say(f"아까 '{short_request(job.label)}' 작업에서 확인이 필요해요.")
            self.turn_ctx = {"request": job.request, "said": [s for s in re.split(r"(?<=[.?!])\s+", job.text) if s]}
            self.handle_approval(ev.payload, queue.Queue(), queue.Queue())
            self.turn_ctx = None
            return
        self.drop_job(job)
        if job.announced:
            return
        job.announced = True
        raw = job.text.split(TIDY_MARK)[0]
        raw = re.sub(r"\n\s*정리?\s*$", "", cut_tool_markup(raw))
        # a first-line tidy (older habit) is not part of the answer either
        raw = re.sub(rf"^\s*{TIDY_MARK}[^\n]*\n", "", raw)
        answer = drop_plan_talk(raw.strip())
        what = short_request(job.label)
        if job.error is not None:
            log.warning("background job %s failed: %s", job.id, job.error)
            self.say(f"아까 '{what}' 작업은 오류로 끝났어요. {explain_error(job.error)}")
            return
        core = norm(re.sub(r"(죄송합니다|죄송해요|네|알겠습니다|알겠어요)[.,!]?", "", answer))
        if len(core) <= 4:
            log.warning("background job %s: no real answer (%r)", job.id, answer[:60])
            self.say(f"아까 '{what}' 작업은 제대로 된 답을 받지 못했어요. 다시 물어봐 주시면 새로 해 볼게요.")
            return
        if job.tool_calls == 0 and ends_with_promise(answer) and not job.nudged:
            # it only announced the work: run it once more in the background, quietly
            log.warning("background job %s only promised: re-asking", job.id)
            again = self.start_job(f"방금 '{answer[-160:]}'라고만 하고 도구를 하나도 쓰지 않았어. 원래 요청 "
                                   f"'{job.request[:150]}'을 지금 실제로 도구로 해서 결과를 말해 줘.", job.session_id)
            again.background, again.nudged, again.label = True, True, job.label
            return
        log.info("background job %s done after %.0fs: %s", job.id, time.time() - job.t0, answer[:120])
        self.say(f"아까 물어보신 '{what}'에 대한 답이 나왔어요.")
        self.show("Hermes", answer)
        self.recent.append((job.label, answer[:200]))
        spoken = 0
        for s in pop_sentences(answer, final=True)[0]:
            if _PLAN_TALK.search(s):
                continue
            if spoken >= spoken_limit():
                self.more.append(s)
                continue
            self.say(s)
            spoken += 1
            if self.interrupt.is_set() or not self.text_q.empty():
                break                                    # the user started talking: let them
        if self.more:
            self.say(CONFIG["more_prompt"])

    def cancel_jobs(self, why: str) -> None:
        """Stop every background request and clear the top panel (an explicit end, '안 불렀어', '작업 취소해')."""
        for j in list(self.jobs):
            if not j.finished:
                j.cancelled = True
                try:
                    if j.resp is not None:
                        j.resp.close()
                except Exception:
                    pass
            self.drop_job(j)
        while not self.job_q.empty():
            try:
                self.job_q.get_nowait()
            except queue.Empty:
                break
        log.info("jobs cancelled (%s)", why)

    def reap_jobs(self) -> None:
        """Give up on a background request that has shown no sign of life for background_idle_sec, or has run
        background_give_up_sec in all (20:21: a TV line became a job that never ended and kept the panel up)."""
        now = time.time()
        for j in self.running_background():
            idle, age = now - j.last, now - j.t0
            if idle > CONFIG["background_idle_sec"] or age > CONFIG["background_give_up_sec"]:
                log.warning("background job %s dropped (idle %.0fs, age %.0fs): %s", j.id, idle, age, j.label[:60])
                j.cancelled = True
                try:
                    if j.resp is not None:
                        j.resp.close()
                except Exception:
                    pass
                self.drop_job(j)
                self.job_q.put(JobEvent("gave_up", j))

    def drop_job(self, job: Job) -> None:
        try:
            self.jobs.remove(job)
        except ValueError:
            pass
        if not any(j.background and not j.finished for j in self.jobs):
            self.side_session = None                     # the main conversation is free again

    def running_background(self) -> list[Job]:
        return [j for j in self.jobs if j.background and not j.finished]

    def session_for_request(self, session_id: str) -> str:
        """The main conversation is busy with a background job: talk in a side conversation meanwhile
        (two requests in one Hermes conversation at once would tangle it)."""
        if not any(j.session_id == session_id and not j.finished for j in self.jobs):
            return session_id
        if not self.side_session:
            self.side_session = f"voice-side-{uuid.uuid4().hex[:12]}"
            busy = "; ".join(f"'{j.request[:80]}'" for j in self.running_background())
            recent = " / ".join(f"사용자: '{q[:100]}' → 너: '{a[:120]}'" for q, a in self.recent)
            self.turn_note = (self.turn_note + " " + (
                f"[음성 앱 메모: 지금 다른 작업({busy})을 백그라운드에서 하는 중이라 이 대화는 따로 받는다. "
                + (f"최근 대화: {recent}. " if recent else "") + "그 작업 결과는 앱이 따로 알려 준다.]")).strip()
            log.info("side conversation %s while the main one is busy", self.side_session)
        return self.side_session

    def handle_approval(self, event: dict, sentences: queue.Queue, pcm_q: queue.Queue) -> None:
        """Hermes paused on a dangerous command: say WHY it wants it (in Korean), then take yes/no/why.
        18:01-18:04: it read 'script execution via -e/-c flag' and asked; the user's '어 실행해, 그래 실행' was
        inside a 30-s TV stretch and dropped, so every request was denied by timeout."""
        run_id = event.get("run_id") or event.get("id")
        desc = str(event.get("description") or "")
        command = str(event.get("command") or "")
        log.info("approval requested: %s | %s", desc, command[:200])
        while not (sentences.empty() and pcm_q.empty()):    # let pending speech finish
            time.sleep(0.1)
        time.sleep(0.3)
        said = (self.turn_ctx or {}).get("said") or []
        reason = next((s for s in reversed(said) if not _PLAN_TALK.search(s) and len(s) > 8), "")
        kind = approval_kind_ko(desc, command)
        if command:
            self.show("Hermes", f"[승인 요청] {command[:300]}")
        explain = (f"{reason} " if reason else "") + f"그러려고 {kind} 해요. 컴퓨터에서 직접 실행되는 명령이라 승인이 " \
                                                    f"필요해요. 명령 내용은 화면에 띄워 뒀어요. 실행할까요?"
        prev, self.barge_ok = self.barge_ok, False       # the reply to our question is an answer, not a barge-in
        self.awaiting_approval = True
        choice = "deny"
        try:
            for attempt in range(2):
                self.say(explain if attempt == 0 else f"{kind} 하려는 거예요. {reason} 실행할까요? 응 또는 아니로 "
                                                       f"대답해 주세요.")
                answer = self.hear(CONFIG["approval_wait_sec"]) or ""
                intent = approval_intent(answer)
                log.info("approval answer %r -> %s", answer, intent)
                if intent == "why" and attempt == 0:
                    continue                             # explain once more, then ask again
                choice = "once" if intent == "yes" else "deny"
                break
        finally:
            self.barge_ok = prev
            self.awaiting_approval = False
        if choice == "deny":
            self.say("승인하지 않으셔서 실행하지 않을게요.")
        body = {"choice": choice}
        if event.get("request_id"):
            body["request_id"] = event["request_id"]
        req = urllib.request.Request(f"http://127.0.0.1:8642/v1/runs/{run_id}/approval",
                                     data=json.dumps(body).encode(), headers={
                                         "Authorization": f"Bearer {self.key}",
                                         "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=15).read()
            log.info("approval %s -> %s", run_id, choice)
        except Exception:
            log.exception("approval post failed")
        self.set_state(THINKING)


_APPROVAL_KIND_KO = [
    (r"-e/-c|script execution", "짧은 프로그램 코드를 바로 실행하려고"),
    (r"delete|remove|rm\b|del\b", "파일을 지우는 명령을 실행하려고"),
    (r"registry|reg\b", "레지스트리를 바꾸는 명령을 실행하려고"),
    (r"install|pip|npm|winget|choco", "프로그램을 설치하는 명령을 실행하려고"),
    (r"shutdown|restart|reboot|stop-computer", "컴퓨터를 끄거나 다시 켜는 명령을 실행하려고"),
    (r"kill|taskkill|stop-process", "실행 중인 프로그램을 강제로 끄려고"),
    (r"curl|wget|invoke-webrequest|download", "인터넷에서 무언가를 내려받으려고"),
]


def approval_kind_ko(desc: str, command: str) -> str:
    text = f"{desc} {command}".lower()
    for pattern, ko in _APPROVAL_KIND_KO:
        if re.search(pattern, text):
            return ko
    return "주의가 필요한 명령을 실행하려고"


_APPROVE_NO = re.compile(r"(아니|아뇨|싫|하지\s?마|말고|안\s?돼|안\s?되|취소|거부|거절|그만|멈춰|중지|노노|\bno\b|nope)", re.I)
_APPROVE_WHY = re.compile(r"(뭐\s?(한다고|하는|하려|할|야|냐|데)|왜|무슨|어떤|뭔데|먼저\s?(얘기|말|설명)|설명|이유)")
_APPROVE_YES = re.compile(r"(승인|실행\s?해|실행해|실행\s?시켜|실행|해\s?줘|해\s?봐|진행|허락|응|어\s?해|네|예|그래|좋아|오케이|ok|"
                          r"okay|yes|돼|괜찮아|알았어|그렇게\s?해)", re.I)


_APPROVE_YES_CLEAR = re.compile(r"(승인|실행\s?해|실행해|실행\s?시켜|해\s?줘|진행\s?해|허락|그래\s?해|그렇게\s?해|오케이|ok)", re.I)


def approval_intent(text: str, clear_only: bool = False) -> str:
    """'yes' | 'no' | 'why' | '' for an answer to '실행할까요?'. Negation wins, then a question, then a yes.
    clear_only: the phrase failed the voice check (maybe the TV), so a bare '네'/'예'/'응' does not approve."""
    t = clean_utterance(fix_asr(text or "")) if text else ""
    if not norm(t):
        return ""
    if _APPROVE_NO.search(t):
        return "no"
    if _APPROVE_WHY.search(t):
        return "why"
    return "yes" if (_APPROVE_YES_CLEAR if clear_only else _APPROVE_YES).search(t) else ""


def apply_volume(pcm: np.ndarray, volume: float) -> np.ndarray:
    """Scale int16 audio; above 100 % a soft limiter (tanh knee) avoids harsh clipping."""
    if abs(volume - 1.0) < 1e-3:
        return pcm
    x = pcm.astype(np.float32) / 32768.0 * volume
    if volume > 1.0:
        knee = 0.8
        over = np.abs(x) > knee
        x[over] = np.sign(x[over]) * (knee + (1 - knee) * np.tanh((np.abs(x[over]) - knee) / (1 - knee)))
    return (np.clip(x, -1, 1) * 32767).astype(np.int16)


def config_mtime() -> float:
    try:
        return (APP_DIR / "config.json").stat().st_mtime
    except OSError:
        return 0.0


def reload_config() -> set[str]:
    """Re-read config.json (written by the settings panel) into CONFIG; returns the keys that changed."""
    try:
        data = json.loads((APP_DIR / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    new = {**DEFAULTS, **data}
    changed = {k for k, v in new.items() if CONFIG.get(k) != v}
    CONFIG.update(new)
    if changed & {"tts_engine", "supertonic_voice", "tts_voice", "supertonic_steps", "supertonic_speed",
                  "greetings", "no_speech_prompt", "not_understood_prompt"}:
        _speech_cache.clear()                                     # fixed prompts re-render in the new voice
        threading.Thread(target=warm_prompts, daemon=True).start()
    if changed:
        log.info("config reloaded: %s", ", ".join(sorted(changed)))
    return changed


def save_settings(**values) -> None:
    """Persist user-changed settings to config.json (merged) and apply them now."""
    path = APP_DIR / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.update(values)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    CONFIG.update(values)


VOL_MIN, VOL_MAX, VOL_STEP = 0.1, 2.0, 0.2
MAX_ECHO_GAIN = 0.4                 # learned echo level never exceeds this (see learn_echo)
_VOL_WORD = re.compile(r"(볼륨|음량|소리|목소리)")
_SYSTEM_VOL = re.compile(r"(컴퓨터|피씨|PC|pc|시스템|윈도우|전체|스피커|유튜브|음악|노래|영상)")
_KO_NUM = {"십": 10, "이십": 20, "삼십": 30, "사십": 40, "오십": 50, "육십": 60, "칠십": 70, "팔십": 80,
           "구십": 90, "백": 100, "백오십": 150, "이백": 200}


def volume_command(text: str, in_context: bool = False) -> tuple[str, float | None] | None:
    """Parse a spoken command for the assistant's own voice volume.
    Returns (action, value): ("set", v) | ("report", None); None if it is not such a command
    (system / media volume requests go to Hermes instead). ``in_context``: a volume command was
    just handled, so follow-ups like "아니 육십 퍼센트로" or "조금만 더" count without the word 볼륨."""
    t = text.replace(" ", "")
    if _SYSTEM_VOL.search(t):
        return None
    follow_up = in_context and re.search(r"(퍼센트|프로|%|\d|더|덜|조금|좀|많이|크게|작게|올려|내려|키워|줄여)", t)
    if not (_VOL_WORD.search(t) or follow_up):
        return None
    cur = CONFIG["tts_volume"]
    m = re.search(r"(\d{1,3})(퍼센트|%|프로)?", t) or None
    if m:
        return "set", int(m.group(1)) / 100
    for word, n in sorted(_KO_NUM.items(), key=lambda kv: -len(kv[0])):
        if re.search(word + r"(퍼센트|프로)", t):
            return "set", n / 100
    if re.search(r"(최대|제일크게|가장크게|끝까지)", t):
        return "set", VOL_MAX
    if re.search(r"(최소|제일작게|가장작게)", t):
        return "set", VOL_MIN
    if re.search(r"(기본|원래|보통|초기화|리셋)", t):
        return "set", 1.0
    big = 2 if re.search(r"(많이|확|더많이|훨씬)", t) else 1
    if re.search(r"덜(줄|작|낮|내)", t):                      # "덜 줄여" = reduce less -> a bit louder
        return "set", cur + VOL_STEP / 2
    if re.search(r"덜(키|크|올|높)", t):                      # "덜 키워" = a bit quieter
        return "set", cur - VOL_STEP / 2
    if re.search(r"(올려|키워|크게|높여|업|키우)", t):
        return "set", cur + VOL_STEP * big
    if re.search(r"(내려|줄여|작게|낮춰|다운|줄이)", t):
        return "set", cur - VOL_STEP * big
    if re.search(r"(몇|얼마|어느정도|지금)", t):
        return "report", None
    return None


_VOICE_WORD = re.compile(r"(목소리|보이스|음성|성우)")
_VOLUME_HINT = re.compile(r"(볼륨|음량|크게|작게|키워|줄여|올려|내려|높여|낮춰|퍼센트|%|프로)")


def voice_command(text: str, awaiting_choice: bool = False) -> tuple[str, str | None] | None:
    """Spoken voice selection: ("set", name) | ("tour", "all"|"female"|"male") | ("report", None) | None."""
    t = text.replace(" ", "")
    if _VOLUME_HINT.search(t):
        return None                                           # "목소리 크게" is a volume command
    if re.search(r"(인식|등록|구별|알아듣|알아들)", t):
        return None                                           # about recognising the USER's voice, not ours
    name = next((n for n in VOICES if n in t), None)
    if name and (awaiting_choice or _VOICE_WORD.search(t) or
                 re.search(r"(바꿔|변경|으로|로해|로할|골라|선택|할래|로가|로부탁)", t)):
        return "set", name
    if not _VOICE_WORD.search(t):
        return None
    if re.search(r"(누구|뭐야|지금|현재|이름이|무슨목소리)", t) and not re.search(r"(바꿔|들려|있어|골라)", t):
        return "report", None
    if re.search(r"(남자|남성)", t):
        return "tour", "male"
    if re.search(r"(여자|여성)", t):
        return "tour", "female"
    if re.search(r"(뭐|어떤|종류|목록|샘플|들려|소개|골라|고를|선택|있어|바꿔|바꾸|변경|다른)", t):
        return "tour", "all"
    return None


_KO_SMALL = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "열": 10, "삼십": 30, "십": 10,
             "이십": 20, "사십": 40, "오십": 50, "육십": 60}


def memory_command(text: str) -> tuple[str, int | None] | None:
    """('reset', None) for '새 대화 시작해' / '다 잊어버려'; ('set', minutes) for '대화 기억 시간 하루로'."""
    t = text.replace(" ", "")
    if re.search(r"(새대화|새로운대화|새로시작|처음부터다시|다잊어|잊어버려|대화초기화|기억(을)?지워|대화리셋)", t):
        return "reset", None
    # "이거 계속 기억해줘" is a fact for Hermes' memory, not this setting: require 대화 / 기억 시간
    if not re.search(r"(대화|기억시간|기억기간|기억하는시간)", t) or \
            not re.search(r"(시간|동안|유지|기억해|기억하지|기억안|하루|일주일|계속|분|무제한|영원)", t):
        return None
    if re.search(r"(기억하지마|기억안|매번새|끄|꺼)", t):
        return "set", 0
    if re.search(r"(계속|무제한|영원|항상|평생)", t):
        return "set", -1
    if "일주일" in t:
        return "set", 7 * 1440
    if "하루" in t:
        return "set", 1440
    if "반나절" in t:
        return "set", 360
    m = re.search(r"(\d+)(분|시간|일)", t) or next(
        (re.search(f"({w})(분|시간|일)", t) for w in sorted(_KO_SMALL, key=len, reverse=True)
         if re.search(f"{w}(분|시간|일)", t)), None)
    if not m:
        return None
    n = int(m.group(1)) if m.group(1).isdigit() else _KO_SMALL[m.group(1)]
    return "set", n * {"분": 1, "시간": 60, "일": 1440}[m.group(2)]


def speaker_command(text: str) -> str | None:
    """'내 목소리 등록해줘' -> enroll | '목소리 등록 지워줘' -> reset | '목소리 구별 꺼줘/켜줘' -> off/on."""
    t = text.replace(" ", "")
    if not re.search(r"(내목소리|제목소리|목소리등록|목소리구별|목소리인식|화자|내음성|제음성|음성인식|음성등록|"
                     r"목소리를?알아|음성을?알아)", t):
        return None
    if re.search(r"(지워|삭제|초기화|없애|리셋)", t):
        return "reset"
    # '내 음성 인식 안 되어 있냐?' / '내 목소리 등록돼 있어?' (04:34: answered with the voice tour, '저는 서연이에요')
    if re.search(r"(되어\s?있|돼\s?있|되있|됐어|됐냐|되나|되냐|있냐|있어\?|있나|맞아|하고\s?있|알아듣고|알아들어|"
                 r"상태|어떻게\s?돼)", t) and not re.search(r"(해줘|해주|다시해|새로)", t):
        return "status"
    if re.search(r"(구별|인식|화자)", t) and re.search(r"(꺼|끄|중지|그만|해제)", t):
        return "off"
    if re.search(r"(구별|인식|화자)", t) and re.search(r"(켜|다시)", t):
        return "on"
    if re.search(r"(등록|기억|학습|배워|익혀|알아들)", t):
        return "enroll"
    return None


_MODEL_PROVIDER = r"(클로드|앤트로픽|엔트로픽|코파일럿|깃허브|제미나이|제미니|재미나이|구글|스트라타|올라마|오라마)"
_MODEL_FAMILY = r"(오퍼스|오푸스|소네트|소넷|하이쿠|페이블|플래시|플래쉬|아르곤|젬마|제마|큐웬|퀜|큐엔|지피티|키미)"


def model_command(text: str, awaiting: bool = False) -> tuple[str, str | None] | None:
    """Hermes model switch by voice (like Discord's /model): ("list"|"report", None) | ("set", spoken name).
    Hand-over phrases ('클로드한테 넘겨/맡겨') stay with the escalation flow."""
    t = text.replace(" ", "")
    if re.search(r"(넘겨|맡겨|에스컬|물어봐|시켜)", t):
        return None
    # 04:51 '구글 클라우드 AI잖아 내가 어플 설치까지' (about the Gemini APP) became a model switch, and '모델 바꾸라는
    # 게 아니라 어플을 열라고' read the model list out loud. Talk about an app, an explanation ('…잖아') or a
    # denial ('…가 아니라') is not a model command.
    if re.search(r"(앱|어플|프로그램|설치|열어|열라|실행|바탕화면|아이콘|창)", t):
        return None
    if re.search(r"잖아요?[.?!]*$", t) or (re.search(r"(아니라|아니고|말라|하지마)", t)
                                          and not re.search(r"(로바꿔|으로바꿔|로해|으로해)", t)):
        return None
    if len(norm(t)) > 40:            # a model name buried in a long ramble (TV mixed in) is not a command
        return None
    named = re.search(_MODEL_PROVIDER, t) or re.search(_MODEL_FAMILY, t)
    modelish = re.search(r"(모델|엔진|인공지능|ai|에이아이|두뇌)", t, re.I)
    if modelish and re.search(r"(지금|현재)", t) and re.search(r"(뭐|무슨|어떤|뭘|누구)", t) and not named:
        return "report", None
    if modelish and re.search(r"(뭐|뭘|어떤|목록|리스트|종류|있어|있나|알려|골라|선택)", t) and not named:
        return "list", None
    if named and (modelish or awaiting or re.search(r"(바꿔|바꾸|변경|교체|로해|으로해|로가|써줘|쓰자|쓸래|로돌려|으로돌려)", t)):
        return "set", text
    if modelish and re.search(r"(바꿔|바꾸|변경|교체)", t):
        return ("set", text) if re.search(r"(원래|기본|처음)", t) else ("list", None)
    return None


SWITCH_MODEL_PY = HERMES_HOME / "scripts" / "switch_model.py"
_LOCAL_PROVIDERS = {"strata", "ollama-local", "llamacpp", "conductor-9b"}


def voice_model_key() -> str:
    """'anthropic/claude-haiku-5-5', or 'default' (Hermes' own model). A Hermes conversation stores the model it
    started with and keeps it ahead of the request's, so a change of this key starts a new conversation."""
    vm = CONFIG.get("voice_model")
    return f"{vm['provider']}/{vm['model']}" if vm and vm.get("provider") and vm.get("model") else "default"


def voice_model_spoken() -> str:
    vm = CONFIG.get("voice_model")
    return (vm.get("spoken") or vm.get("model")) if vm else "헤르메스 기본 로컬 모델"


def model_ladder() -> list[dict] | None:
    """The step-up models from the voice model upward (Haiku -> Sonnet -> Opus), or None when step-up is off or
    the voice model is not on the ladder."""
    if not CONFIG.get("step_up_enabled"):
        return None
    vm, ladder = CONFIG.get("voice_model"), CONFIG.get("voice_model_ladder") or []
    if not vm:
        return None
    i = next((k for k, m in enumerate(ladder) if m["model"] == vm.get("model") and m["provider"] == vm.get("provider")),
             None)
    return ladder[i:] if i is not None and len(ladder) - i > 1 else None


_PUSHBACK = re.compile(r"(아니\s?그게|그게\s?아니|왜\s?안\s?(해|돼|되|했)|못\s?(알아|하|찾)|다시\s?(해|해봐|해\s?줘|찾아)|제대로|"
                       r"틀렸|안\s?되잖|안\s?했잖|못\s?했잖|엉뚱|이상한\s?(소리|거)|그거\s?아니)")


def is_pushback(text: str) -> bool:
    """'아니 그게 아니라', '왜 안 해', '다시 해 봐', '제대로 해': the last answer missed. Short remarks only - a long
    new request that happens to contain '다시' is a new request."""
    return len(norm(text)) <= 40 and bool(_PUSHBACK.search(text))


def brain_command(text: str) -> str | None:
    """'클라우드로 바꿔' -> 'cloud', '로컬로 바꿔 / 기본 모델로 돌려' -> 'local' (the voice conversation only)."""
    t = text.replace(" ", "")
    if not re.search(r"(바꿔|바꾸|변경|전환|써줘|쓰자|쓸래|로해|으로해|돌려|가자)", t):
        return None
    if re.search(r"(클라우드|cloud|온라인모델|api모델)", t, re.I):
        return "cloud"
    if re.search(r"(로컬|local|기본모델|원래모델|내컴퓨터모델|스트라타)", t, re.I) and not re.search(r"(올라마|오라마)", t):
        return "local"
    return None


_PROVIDER_WORDS = [("claude", "클로드"), ("anthropic", "클로드"), ("gemini", "제미나이"), ("google", "구글"),
                   ("copilot", "코파일럿"), ("openai", "오픈에이아이"), ("strata", "스트라타"), ("ollama", "올라마")]
_SPOKEN_MODEL_WORDS = {"sonnet": "소네트", "opus": "오퍼스", "haiku": "하이쿠", "fable": "페이블", "flash": "플래시",
                       "pro": "프로", "argon": "아르곤", "qwen": "큐웬", "gemma": "젬마"}


def spoken_model_name(cur: dict) -> str:
    """A name to say out loud. A provider Hermes has no Korean name for came out raw
    ('claude-subscription-directsdk-experimental의 sonnet'); make it '클로드 구독의 소네트'."""
    spoken = cur.get("spoken") or ""
    if not re.search(r"[a-z]+-[a-z]+-", spoken):
        return spoken
    prov = (cur.get("provider") or "").lower()
    name = next((ko for en, ko in _PROVIDER_WORDS if en in prov), prov.split("-")[0])
    if "subscription" in prov:
        name += " 구독"
    model = cur.get("model") or ""
    parts = [_SPOKEN_MODEL_WORDS.get(p, p) for p in re.split(r"[-_\s]+", model.lower()) if p]
    return f"{name}의 {' '.join(parts)}"


_HERMES_PY: Path | None = None       # a Hermes venv that can really import Hermes (found once, then reused)


def hermes_python(env: dict) -> Path | None:
    """The newest Hermes venv that can import hermes_cli. 'Newest' alone broke on 11-17: Hermes left a
    half-made environment (no hermes_cli, so switch_model.py died with ModuleNotFoundError and '모델 뭐야'
    got '목록을 가져오지 못했어요')."""
    global _HERMES_PY
    if _HERMES_PY is not None and _HERMES_PY.exists():
        return _HERMES_PY
    venvs = sorted((HERMES_HOME / "installs").glob(f"*/environments/*/{pc.VENV_PY_GLOB}"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for py in venvs:
        try:
            ok = subprocess.run([str(py), "-c", "import hermes_cli.inventory"], capture_output=True, timeout=60,
                                env=env, creationflags=NO_WINDOW).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            _HERMES_PY = py
            log.info("switch_model: using Hermes venv %s", py.parent.parent.parent.name)
            return py
        log.warning("switch_model: skipping Hermes venv without hermes_cli: %s", py.parent.parent.parent.name)
    return None


def run_switch_model(*args: str, timeout: float = 120) -> dict | None:
    """switch_model.py runs in Hermes' own venv (it uses Hermes' provider catalog and config writer)."""
    global _HERMES_PY
    env = {**os.environ, "HERMES_HOME": str(HERMES_HOME), "PYTHONPATH": str(HERMES_HOME / "hermes-agent"),
           "PYTHONIOENCODING": "utf-8"}
    py = hermes_python(env)
    if py is None:
        log.error("switch_model: no Hermes venv can import hermes_cli")
        return None
    try:
        r = subprocess.run([str(py), str(SWITCH_MODEL_PY), *args], capture_output=True, timeout=timeout,
                           env=env, creationflags=NO_WINDOW)
        if r.returncode != 0 and b"ModuleNotFoundError" in r.stderr:      # that venv broke since: look again
            _HERMES_PY = None
            py = hermes_python(env)
            if py is not None:
                r = subprocess.run([str(py), str(SWITCH_MODEL_PY), *args], capture_output=True, timeout=timeout,
                                   env=env, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        log.error("switch_model %s timed out", args)
        return None
    out = r.stdout.decode("utf-8", "replace").strip().splitlines()
    log.info("switch_model %s -> rc %d %s", args, r.returncode, (out[-1] if out else r.stderr.decode("utf-8", "replace"))[:300])
    try:
        return json.loads(out[-1]) if out else None
    except ValueError:
        return None


def describe_models(data: dict) -> str:
    """Speakable summary of what Hermes can switch to (newest model per family, duplicates folded)."""
    parts = []
    for p in data["providers"]:
        if p["provider"] in ("copilot-acp", "llamacpp"):
            continue                                  # same models as 코파일럿 / 올라마
        names = list(dict.fromkeys(m["spoken"] for m in p["models"] if re.search(r"[가-힣]", m["spoken"])))
        if p["provider"] == "copilot":
            parts.append("깃허브 코파일럿으로도 클로드, 제미나이, 지피티 모델을 쓸 수 있어요")
            continue
        if names:
            label = p["name"]
            if not re.search(r"[가-힣]", label):          # 'Claude Subscription DirectSDK (Experimental)'
                label = spoken_model_name({"provider": p["provider"], "model": "", "spoken": "x-x-"}).rstrip("의 ")
            parts.append(f"{label}{'은' if has_batchim(label) else '는'} {', '.join(names[:5])}")
    return "고를 수 있는 모델은 " + ". ".join(parts) + "."


_END_WORD = re.compile(r"(그만|그만해|그만하자|꺼져|꺼|끝|끝내|종료|종료해|됐어|됐고|닥쳐|잘자|잘가|수고했어|대화종료|stop)"
                       r"(요|줘|라|라고)?$", re.I)
_END_FILLER = {"아", "야", "이제", "그냥", "좀", "제발", "헤르메스", "너", "빨리", "됐고", "다", "해", "요", "줘", "라고", "했지",
               "했잖아", "말고", "더", "이만", "오늘은", "그럼"}


_PROMISE = re.compile(r"(켜|열어|실행|찾아|틀어|검색|확인|띄워|재생|보여|알아|바꿔|설정|정리|만들어|보내)"
                      r"\s?(드릴게요|줄게요|볼게요|드리겠|보겠|할게요|하겠습니다|드릴께요|줄께요|볼께요)")
# 21:30 '오늘 주요 뉴스 좀 읽어보라니까' (and even '뉴스 읽어줘', '뉴스 들려줘') was dropped as 'not a request': the verbs
# 읽다/들려주다/말하다 were missing, and no general '…줘 / …봐 / …보라니까' ending was accepted.
_ACTION_REQ = re.compile(r"(켜|열어|실행|찾아|틀어|검색|확인|띄워|재생|보여|알아봐|알려|바꿔|설정|정리|만들어|보내|꺼|닫아|"
                         r"줄여|높여|올려|내려|해\s?줘|해\s?봐|할\s?수\s?있|읽어|들려|말해|브리핑|요약|설명|추천|번역|계산|"
                         r"적어|기억해|"
                         r"(?:줘|줄래|봐|보라니까|보라고|봐봐|달라니까|달라고|하라니까|하라고)요?\s*[.?!~]*\s*$)")


def is_promise(answer: str) -> bool:
    """An answer that only announces an action ('크롬을 켜드릴게요.') and is short enough to be nothing else."""
    return bool(answer) and len(answer) <= 80 and bool(_PROMISE.search(answer))


# 17:15-17:16: '지금 바로 견적 짜드리겠습니다… 최신 가격을 확인하겠습니다' / '네, 지금 바로 견적 짜고 있습니다' and the turn
# ended with no tool at all - three times, then the app went quiet. The LAST sentence is the tell, whatever was asked.
_PROMISE_END = re.compile(r"(드리겠습니다|드릴게요|드릴께요|하겠습니다|할게요|보겠습니다|볼게요|봐야겠(네요|어요|습니다)|"
                          r"(확인|검색|진행|작업|준비)\s?중(이에요|입니다|이에요)|(짜|찾|만들|정리하|알아보)고\s?있(습니다|어요)|"
                          r"잠시만\s?기다려\s?주세요)[.!…]*\s*$")


def ends_with_promise(answer: str) -> bool:
    """The answer stops on an announcement ('…견적 짜드리겠습니다.') instead of a result or a question."""
    a = (answer or "").strip()
    if not a or a.endswith("?"):
        return False
    last = re.split(r"(?<=[.!?])\s+", a)[-1]
    # '그 숫자만 알려주시면 판단해 드릴게요' waits for the USER (17:49: nudged twice by mistake and confused Hermes)
    if re.search(r"(시면|으시면|주시면|하시면|면\s|다면|거든|알려\s?주|말씀해\s?주)", last):
        return False
    # '다음부터는 그런 응답은 안 하게 할게요' is an apology about the future, not work left undone (19:44: nudged,
    # and Hermes made up a search to have something to show)
    if re.search(r"(다음부터|앞으로|이제부터|다음엔|다음에는|조심|주의)", last) or re.search(r"(죄송|미안)", a[:40]):
        return False
    return bool(_PROMISE_END.search(last))


def is_action_request(text: str) -> bool:
    return bool(_ACTION_REQ.search(text))


# ── tidy what the user said before it goes to Hermes (rules only: instant, and they never add or change content.
# An LLM rewrite took 9-10 s on the CPU and turned '유튜브 닫으라고' into '다들 유튜브를 닫으라고 해') ──
_FILLER_LEAD = re.compile(r"^(?:(?:어+|아+|음+|으음|흠|에이?|저기|저|야|자|막|뭐야|아이씨|아씨|어머|우와|와)[,.!?…~]*\s+)+")
_SWEAR = re.compile(r"(?:(?<![가-힣])(?:야\s+)?(?:이|이런|저)\s+)?(?:(?:멍청한|명청한|명초한|미친|개)\s*)?"
                    r"(?<![가-힣])(시발|씨발|ㅅㅂ|개새끼|새끼|병신|미친놈|비형신)(?:야|아)?(?![가-힣])[,.!?]*")
_FILLER_MID = re.compile(r"(?<=\s)(?:음+|으음|어+)(?=\s)\s*")
_NAG_MID = re.compile(r"\s*(몇\s?번을[^.?!]*?(얘기|말)하냐고|천\s?번은\s?(얘기|말)했다)")
_WORD_REPEAT = re.compile(r"(?<![\w가-힣])([가-힣A-Za-z][\w가-힣]*)(?:[,\s]+\1(?![\w가-힣]))+")   # not '1시 1시 반'
_PHRASE_REPEAT = re.compile(r"(?<![\w가-힣])((?:[가-힣A-Za-z][\w가-힣]*\s+){1,3}[가-힣A-Za-z][\w가-힣]*)(?:[,\s]+\1(?![\w가-힣]))+")
_NAG = re.compile(r"^(몇\s?번을.*(얘기|말)하냐고|천\s?번은\s?(얘기|말)했다|내가\s?(몇\s?번|분명히).*(말|얘기)했잖아)$")
_COMMAND_ENDINGS = [            # reported / nagging commands -> a plain request (at the end of a clause)
    (r"해\s?(?:달라고|달라니까|보라고|보라니까|라고|라니까)", "해 줘"),
    (r"하라고|하라니까", "해 줘"),
    (r"닫으라고|닫으라니까", "닫아 줘"),
    (r"멈추라고|멈추라니까", "멈춰 줘"),
    (r"끄라고|끄라니까", "꺼 줘"),
    (r"(켜|꺼|열어|닫아|틀어|찾아)라(?:고|니까)?", r"\1 줘"),
    (r"([가-힣]+?)\s?주라고", r"\1 줘"),
    (r"([가-힣]+?)\s?(?:달라고|달라니까|달라니깐)", r"\1 줘"),
    (r"([가-힣]+?)\s?보라고|([가-힣]+?)\s?보라니까", r"\1\2 줘"),
    (r"줘\s?봐", "줘"),
]
# The specific verbs may also be rewritten mid-clause ('유튜브 닫으라고 유튜브를 닫으라고' said twice in one
# breath); the generic '…달라고/보라고/주라고' only at the end ('알아달라 달라고 했잖아' must stay as it is).
_COMMAND_ENDINGS = [(re.compile(p + (r"(?=[.?!]*$|\s)" if i < 6 else r"(?=[.?!]*$)")), r)
                    for i, (p, r) in enumerate(_COMMAND_ENDINGS)]


def _drop_doubled(core: str) -> str:
    """'유튜브 닫아 줘 유튜브를 닫아 줘' (said twice in one breath) -> '유튜브를 닫아 줘' (the later half)."""
    words = core.split()
    best, cut = 0.0, None
    for i in range(1, len(words)):
        a, b = norm(" ".join(words[:i])), norm(" ".join(words[i:]))
        if len(a) < 3 or len(b) < 3 or abs(len(a) - len(b)) > 0.25 * max(len(a), len(b)):
            continue                                    # halves of about the same size only
        r = difflib.SequenceMatcher(None, a, b).ratio()
        if r >= 0.8 and r > best:
            best, cut = r, i
    return " ".join(words[cut:]) if cut else core


PC_HELPER = pc.pc_helper_command()[-1]
_QUICK_VERB_OPEN = r"(?:열어|켜|틀어|실행해|실행시켜|띄워)"
_QUICK_VERB_CLOSE = r"(?:닫아|꺼|종료해|끝내)"
_QUICK = re.compile(rf"^(?P<name>[가-힣A-Za-z0-9][가-힣A-Za-z0-9 ]{{0,18}}?)\s*(?:을|를)?\s*(?:좀\s*)?"
                    rf"(?P<verb>{_QUICK_VERB_OPEN}|{_QUICK_VERB_CLOSE})\s*(?:줘|주세요|줄래|봐|봐\s?줘)?[.?!\s]*$")
# anything more than 'open/close <app>' is Hermes' job (search terms, channels, latest video, settings ...)
_QUICK_NOT = re.compile(r"(에서|검색|최신|채널|영상|동영상|숏츠|쇼츠|노래|음악|뉴스|볼륨|소리|목소리|화면|컴퓨터|피씨|"
                        r"모니터|불|알림|와이파이|블루투스|이거|그거|저거|거기|다시|전부|모두|다|"
                        r"열고|켜고|틀고|닫고|끄고|하고|그리고|랑|및|,)")      # two things at once: Hermes


_YT_PREFIX = r"(?:(?:유튜브|유투브|youtube)\s*(?:에서|에)?\s*)?"
_YT_VERB = r"(?:좀\s*)?(?:열어|틀어|켜|재생해|재생|보여|들어가|가|띄워)\S*\s*(?:줘|주세요|줄래|봐)?[.?!\s]*$"
_YT_LATEST = re.compile(rf"^{_YT_PREFIX}(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*"
                        rf"(?:유튜브\s*)?(?:채널\s*(?:의|에서|에|들어가서|가서|들어가|열고|열어서)?\s*)?"
                        rf"(?:(?:최신|최근|새로\s?올라온|새)\s*(?P<kind>동영상|영상|숏츠|쇼츠|숏폼)|(?P<kind2>숏츠|쇼츠))"
                        rf"\s*(?:을|를)?\s*{_YT_VERB}", re.I)
_YT_CHANNEL = re.compile(rf"^{_YT_PREFIX}(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*"
                         rf"(?:유튜브\s*)?채널\s*(?:을|를|로|에)?\s*{_YT_VERB}", re.I)
# '연합뉴스 유튜브 틀어줘', '연합 뉴스 유튜브로 들어가 줘' (no word 채널): the channel, not the YouTube home page
_YT_NAMED = re.compile(rf"^(?P<name>[가-힣A-Za-z0-9@_.][가-힣A-Za-z0-9@_. ]{{0,24}}?)\s*(?:의\s*)?(?:유튜브|유투브|youtube)"
                       rf"\s*(?:로|에|를|을)?\s*{_YT_VERB}", re.I)
_FIX_TERM = re.compile(r"^(?P<a>[가-힣A-Za-z0-9]+?)(?:이|가)?\s*(?:,\s*)?아니(?:라|고)\s*,?\s*(?P<b>[가-힣A-Za-z0-9 ]+?)"
                       r"(?:이야|야|이라고|라고|요)?[.?!\s]*$")


def apply_term_fix(text: str, last: str) -> str | None:
    """Right after a request: '연암이 아니라 연합' -> the last request with 연암 replaced by 연합 (04:22: this went to
    Hermes as a new request, 83 s). None if it is not that shape or the word is not in the last request."""
    m = _FIX_TERM.match((text or "").strip())
    if not m or not last:
        return None
    a, b = m.group("a"), m.group("b").strip()
    if len(a) < 2 or a not in last or not b:
        return None
    return last.replace(a, b, 1)


_GAMES_ASK = re.compile(r"(깔린|깔려\s?있는|설치된|설치돼\s?있는|설치되어\s?있는|있는)\s*게임.*(뭐|뭘|알려|목록|있어|있나|몇)"
                        r"|게임\s*(목록|리스트)|무슨\s*게임.*(깔려|설치)")
_SIZE_ASK = re.compile(r"^(?P<name>[가-힣A-Za-z0-9 ]{2,24}?)\s*(?:의\s*)?(?:게임\s*)?(?:용량|크기|설치\s?용량)\s*(?:이|은|는|가)?\s*"
                       r"(?:얼마|몇|어느\s?정도|어떻게|알려)")


_DEICTIC = re.compile(r"^(여기|여기서|여기에서|거기|거기서|이|그|저|이\s?채널|그\s?채널|이\s?채널에서|그\s?채널에서|"
                      r"이거|그거|현재|지금|방금|이\s?유튜버|그\s?유튜버)$")
_NOT_A_NAME = re.compile(r"(동영상|영상|없어|있어|안\s?돼|안\s?되|라고|해서|인데|는데|했는데|틀어|재생)")
_PLAYPAUSE = re.compile(r"(재생\s?(을|이)?\s?(눌러|좀\s?눌러|해\s?줘|시켜|안\s?(돼|되))|일시\s?정지|영상\s?(멈춰|정지|다시\s?틀어)|"
                        r"(일시\s?정지|재생)\s?(풀어|해제))")


def press_media_play_pause() -> None:
    """The keyboard's play/pause media key: the browser playing the video toggles it (19:08 '재생을 눌러줘야지':
    Hermes said it could not press play)."""
    pc.media_key("playpause")                             # VK_MEDIA_PLAY_PAUSE / playerctl play-pause


def quick_pc_command(text: str) -> tuple[str, str] | None:
    """'유튜브 틀어줘' / '메모장 열어 줘' / '크롬 꺼 줘' -> ('open'|'close', name): the app runs pc_helper itself.
    Hermes took 5-60 s just to decide to call this one command (re-reading its 30k-token conversation).
    '위폴 채널 열어줘' -> ('channel', '위폴'), '위폴 최신 동영상 틀어줘' -> ('latest', '위폴') (04:13: Hermes took 86 s:
    a web search for the address, then a second pass over 5k tokens of results)."""
    t = (text or "").strip()
    if _PLAYPAUSE.search(t) and len(norm(t)) <= 24:
        return "playpause", ""
    # '여기 컴퓨터에 깔린 게임이 뭐가 있어' / '크림슨 데저트 용량이 얼마야': read from this PC every time (05:24 Hermes
    # answered from its earlier reply instead, with the old misreading '크림데저트')
    if _GAMES_ASK.search(t):
        return "games", ""
    m = _SIZE_ASK.match(t)
    if m and not re.search(r"(디스크|드라이브|컴퓨터|메모리|램|하드|ssd)", m.group("name"), re.I):
        # '존 보이드는 용량이' (05:27): the topic particle is not part of the name
        return "size", re.sub(r"(?<=[가-힣])(은|는|이|가|의)$", "", m.group("name").strip())
    m = _YT_LATEST.match(t)
    if m and len(m.group("name").split()) <= 3:
        kind = m.group("kind") or m.group("kind2") or ""
        return ("shorts" if re.search(r"숏|쇼츠", kind) else "latest"), m.group("name").strip()
    m = _YT_CHANNEL.match(t)
    if m and len(m.group("name").split()) <= 3:
        return "channel", m.group("name").strip()
    m = _YT_NAMED.match(t)          # channel names may contain 뉴스/음악 ('연합뉴스'): a narrower exclusion list
    if m and len(m.group("name").split()) <= 3 and \
            not re.search(r"(에서|검색|영상|동영상|숏츠|쇼츠|이거|그거|저거|거기|다시|열고|켜고|그리고|,)", m.group("name")) \
            and m.group("name").strip() not in ("음악", "노래", "뉴스", "영상", "동영상", "게임", "먹방"):
        return "channel", m.group("name").strip()
    m = _QUICK.match(t)
    if not m:
        return None
    name = re.sub(r"\s+", " ", m.group("name")).strip()
    if not name or len(name.split()) > 3 or _QUICK_NOT.search(name):
        return None
    # '한번 확인해보고 열어줘' is not an app called '한번 확인해보고' (04:50): no verb forms or filler in a name
    if re.search(r"(한번|확인|해보|해서|그냥|지금|이제|빨리|좀)", name) or \
            any(re.search(r"(고|서|면|는데|해|하는|하자)$", w) for w in name.split()):
        return None
    return ("close" if re.fullmatch(_QUICK_VERB_CLOSE, m.group("verb")) else "open"), name


def isolate_command(text: str) -> tuple[str, str] | None:
    """'메모장 열어줘. 아까 이거 얼마? 뭐라고?' (04:17: the TV kept talking after the user, and the speaker check kept
    all 9.9 s) -> ('메모장 열어줘.', '아까 이거 얼마? 뭐라고?'). One clause is a whole app command and no other clause
    asks for anything: the rest is background, not part of the request. None = use the whole text."""
    clauses = [c.strip() for c in re.split(r"(?<=[.?!])\s+", (text or "").strip()) if c.strip()]
    if len(clauses) < 2:
        return None
    hits = [i for i, c in enumerate(clauses) if quick_pc_command(c)]
    if len(hits) != 1:
        return None
    others = [c for i, c in enumerate(clauses) if i != hits[0]]
    if any(_CORRECTION_ACTION.search(c) for c in others):    # '메모장 열어줘. 그리고 크롬도 켜 줘' is two requests
        return None
    if any(re.search(r"(왜|잖아|네가|너가|니가)", c) for c in others):   # said to us ('제미나이가 왜 없어?'), not TV
        return None
    return clauses[hits[0]], " ".join(others)


AGENT_LOG = HERMES_HOME / "logs" / "agent.log"
_API_IN = re.compile(r"API call #\d+: .*? in=(\d+)")


def hermes_context_tokens(session_id: str) -> int | None:
    """Size of the conversation as Hermes last sent it to the model ('[voice-…] … API call #3: … in=37522').
    The gateway API has no field for it (its session totals are cumulative), but agent.log records every call."""
    try:
        with open(AGENT_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    tag = f"[{session_id}]"
    for line in reversed(tail.splitlines()):
        if tag in line:
            m = _API_IN.search(line)
            if m:
                return int(m.group(1))
    return None


_STORE_KO = {"Steam": "스팀", "Epic Games": "에픽게임즈", "Xbox/Microsoft Store": "엑스박스", "기타": "그 밖에"}


def speak_game_list(out: str) -> str:
    """'설치된 게임 5개\n[Steam] Crimson Desert Enhanced(크림슨 데저트), …' -> one spoken sentence with the Korean
    names ('스팀에는 크림슨 데저트, 프로젝트 좀보이드, 림월드가 있고, 엑스박스에는 마인크래프트 두 가지가 있어요')."""
    total = re.search(r"설치된 게임 (\d+)개", out)
    parts = []
    for store, items in re.findall(r"^\[([^\]]+)\]\s*(.+)$", out, re.M):
        names = []
        for item in re.split(r",\s*(?![^()]*\))", items):
            ko = re.search(r"\(([^()]*[가-힣][^()]*)\)\s*$", item)
            names.append(ko.group(1) if ko else re.sub(r"\s*\([^)]*\)\s*$", "", item).strip())
        counted = []
        for n in dict.fromkeys(names):
            c = names.count(n)
            counted.append(f"{n} {ko_normalize.native(c)} 가지" if c > 1 else n)
        parts.append(f"{_STORE_KO.get(store, store)}에는 {', '.join(counted)}")
    if not parts:
        return speakable(out.splitlines()[-1] if out else "") or "게임 목록을 가져오지 못했어요."
    head = f"설치된 게임은 {total.group(1)}개예요. " if total else ""
    return head + "가 있고, ".join(parts) + "가 있어요."


def run_pc_helper(mode: str, name: str, timeout: int = 60) -> tuple[bool, str]:
    args = [*pc.pc_helper_command(), "-Mode", mode]
    if name:                                             # 'games' takes no name; an empty -Name is a parse error
        args += ["-Name", name]
    res = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    out = res.stdout.decode("utf-8", "replace").strip()
    return res.returncode == 0, out


TIDY_MARK = "정리:"
# 05:20: '사용자가 컴퓨터에 설치된 게임 목록을 알려달라고 했습니다. 메모리 규칙 2에 따라 .ps1을 games 모드로 호출해야
# 합니다.' was read aloud - the model's plan, not an answer.
_PLAN_TALK = re.compile(r"^\s*사용자(가|는|께서)\s.*(했습니다|물어봤습니다|물었습니다|요청했습니다|원합니다|원하고 있습니다)[.]?\s*$"
                        r"|메모리\s?(규칙|지침)|(규칙|지침)\s?\d+\s?(에\s?따라|대로)|(\.ps1|모드로\s?호출|도구를\s?(호출|사용)해야)"
                        # 05:27: '음성 앱 메모에서 pchelper가 … 실패한 걸 보면 … 찾아야 합니다', '… 다시 확인해야 합니다'
                        r"|음성\s?앱\s?메모|pc_?helper|pchelper|피씨\s?헬퍼"
                        r"|(확인|검색|조회|호출|실행|찾아|찾)(해)?야\s?(합니다|해요|겠습니다|겠어요|한다)")


def drop_plan_talk(text: str) -> str:
    """The answer without Hermes' thinking-out-loud sentences (for the chat bubble; speech skips them one by one)."""
    parts = re.split(r"(?<=[.?!])\s+", text)
    return " ".join(p for p in parts if not _PLAN_TALK.search(p)).strip()

_CORRECTION = re.compile(r"[,\s]+(?:아\s+|어\s+)?(?:아니다|아니야|아니고|아니|말고)[,.\s]+")
_CORRECTION_ACTION = re.compile(r"(열어|켜|틀어|찾아|검색|알려|보여|띄워|재생|닫아|꺼|바꿔|들어가|보내|적어|써|해\s?줘|줘)")


def _apply_correction(core: str) -> str:
    """'메모장 아니 유튜브 틀어줘' -> '유튜브 틀어줘', '메모장 열어줘 아니다 유튜브 열어줘' -> '유튜브 열어줘'.
    Only when the part after the correction is a whole request (has its own verb) and what it replaces is short
    or a whole request too; '지수한테 보내 줘 아니다 수진이한테' is left for Hermes (the verb is in the first part)."""
    parts = _CORRECTION.split(" " + core)
    if len(parts) < 2:
        return core
    left, right = parts[-2].strip(), parts[-1].strip()
    if not left or not _CORRECTION_ACTION.search(right):
        return core
    if len(left.split()) <= 3 or _CORRECTION_ACTION.search(left):
        return right
    return core


def clean_utterance(text: str) -> str:
    """'어 뭐야 뉴스 정리해 달라고.' -> '뉴스 정리해 줘.'  Removes fillers, swearing, repeats and nagging,
    turns reported commands into plain requests. Never adds words; returns the original if nothing is left."""
    clauses = [c.strip() for c in re.split(r"(?<=[.?!])\s+", text.strip()) if c.strip()]
    out: list[str] = []
    for c in clauses:
        c = _SWEAR.sub("", c)
        c = _NAG_MID.sub("", c)
        c = _FILLER_LEAD.sub("", c).strip()
        c = _FILLER_MID.sub("", c)
        c = _PHRASE_REPEAT.sub(r"\1", c)                   # '알려 달라고 알려 달라고' -> once
        c = _WORD_REPEAT.sub(r"\1", c)
        core = c.rstrip(".?!… ")
        if not core or _NAG.match(core):
            continue
        end = c[len(core):].strip() or ""
        for pat, rep in _COMMAND_ENDINGS:
            core = pat.sub(rep, core)
        core = _apply_correction(core)
        core = _drop_doubled(core)
        n = norm(core)
        if len(n) <= 1 and len(clauses) > 1:          # a lone '아.' / '응.' between real clauses
            continue
        # the same thing said twice ('유튜브 닫아 줘. 유튜브를 닫아 줘.'): keep the later, usually clearer one
        if out and difflib.SequenceMatcher(None, norm(out[-1]), n).ratio() >= 0.8:
            out.pop()
        out.append(core + (end if end in (".", "?", "!") else ("?" if end.startswith("?") else ".")))
    out = _drop_junk_clauses(out)
    cleaned = re.sub(r"\s{2,}", " ", " ".join(out)).strip()
    return cleaned if len(norm(cleaned)) >= 2 else text


_VOCAB_ONLY = re.compile(r"^(?:(?:메모장|헤르메스|오퍼스|스트라타|큐웬|유튜브)(?:은|는|이|가|을|를|도|에|,)?\s*)+[.?!]?$")
_DANGLING = re.compile(r"\s+(?:더|저|그|좀|아|어|음|네)[.?!]?$")
_POLITE_END = re.compile(r"(요|습니다|니다|세요|죠|까요)[.?!]?$")
_REQUEST = re.compile(r"(줘|주세요|해\s?줘|해\s?봐|알려|켜|꺼|열어|닫아|틀어|찾아|바꿔|들어가)")


def _drop_junk_clauses(clauses: list[str]) -> list[str]:
    """Meaningless pieces the ASR wrote down with the request (01:5x-02:5x logs): the vocabulary on its own
    ('메모장은 헤르메스 오퍼스'), a dangling syllable ('…필요해요? 더'), and - only at the start or end - a polite
    non-request line when the user talks to Hermes in banmal (TV: '가수 더 필요해요?')."""
    kept = [c for c in clauses if not _VOCAB_ONLY.match(c)]
    kept = [_DANGLING.sub(lambda m: "." if m.group(0).strip()[-1:] not in ".?!" else m.group(0).strip()[-1:], c)
            if len(norm(c)) > 3 else c for c in kept]
    kept = [c for c in kept if len(norm(c)) > 1 or len(kept) == 1]
    banmal = [c for c in kept if not _POLITE_END.search(c)]
    if len(kept) >= 2 and banmal and any(_REQUEST.search(c) or c.endswith("?") or "잖아" in c for c in banmal):
        while len(kept) >= 2 and _POLITE_END.search(kept[-1]) and not _REQUEST.search(kept[-1]):
            kept.pop()
        while len(kept) >= 2 and _POLITE_END.search(kept[0]) and not _REQUEST.search(kept[0]):
            kept.pop(0)
    return kept or clauses


_CONTINUE = re.compile(r"(계속|이어서|마저|나머지|그\s?다음|다음\s?거|더\s?(말해|알려|들려|얘기|해\s?봐)|끊지\s?말고)")
_DETAIL = re.compile(r"(자세히|자세하게|구체적|상세|더\s?길게|풀어서)")


def followup_kind(text: str) -> str | None:
    """'계속 하라고 좀', '끊지 말고 계속 해' -> 'continue'; '더 자세히 해' -> 'detail'; a new request -> None.
    Only short remarks count: '계속' inside a longer, different request is that request."""
    if len(norm(text)) > 20:
        return None
    if _DETAIL.search(text):
        return "detail"
    if _CONTINUE.search(text):
        return "continue"
    return None


def is_more_command(text: str) -> bool:
    """'계속', '계속해 줘', '더 말해 봐', '나머지도 알려 줘', '응 계속' -> read the rest of a long answer."""
    t = re.sub(r"[^\w가-힣]", "", text)
    return bool(re.fullmatch(r"(응|네|어|그래)?(계속|계속해|더|나머지|그다음|다음|마저)(도)?(말해|알려|들려|읽어|해|얘기해)?"
                             r"(줘|봐|주세요|줄래)?(요)?", t))


def is_end_command(text: str) -> bool:
    """'그만', '꺼져', '아 그냥 꺼져', '이제 됐어 종료해' -> end the conversation (Hermes never sees it)."""
    if norm(text) in {norm(w) for w in CONFIG["stop_words"]}:
        return True
    words = re.sub(r"[.,!?~…]+", " ", text).split()
    return bool(words) and any(_END_WORD.match(w) for w in words) and \
        all(_END_WORD.match(w) or w in _END_FILLER for w in words)


def is_restart_command(text: str) -> bool:
    """'앱 재시작해 줘' / '헤르메스 보이스 다시 시작해' — this app only (PC / gateway restarts go to Hermes)."""
    t = text.replace(" ", "").lower()
    # ASR often hears 재시작 as 제시작 / 재 시작
    return bool(re.search(r"(재시작|제시작|재기동|다시시작|리스타트|restart|껐다켜|껐다가켜|재실행|제실행|다시실행|다시켜)", t)
                and re.search(r"(앱|어플|보이스|음성|헤르메스|프로그램|너)", t)
                and not re.search(r"(컴퓨터|피씨|pc|윈도우|게이트웨이|스트라타|서버|디스코드)", t))


def restart_app() -> None:
    """Start the new instance first (it waits for our single-instance mutex), then exit."""
    env = {**os.environ, "HERMES_VOICE_RESTART": "1"}
    args = [str(pc.venv_python(gui=True)), str(APP_DIR / "hermes_voice.py"), *sys.argv[1:]]
    try:
        pc.spawn_detached(args, cwd=str(APP_DIR), env=env)
    except OSError:
        log.exception("restart: could not start the new instance")
    log.info("restarting app")
    os._exit(0)


def norm(s: str) -> str:
    return re.sub(r"[^\w가-힣]", "", s).lower()


_NEGATIVE = re.compile(r"(아니|아뇨|싫|하지\s?마|말고|안\s?돼|안\s?되|노노|취소|그만|멈춰|중지|왜|뭔|무슨|잠깐|"
                       r"기다려|보류|거절|nope|\bno\b)", re.I)
_AFFIRMATIVE = re.compile(r"^(응|어|네|예|그래|좋아|좋습니다|오케이|ok|okay|yes|진행|승인|실행|해)", re.I)


def is_yes(text: str) -> bool:
    """Strict approval: a short, clearly affirmative answer with no negation/complaint in it."""
    if not text or _NEGATIVE.search(text):
        return False
    t = norm(text)
    return bool(_AFFIRMATIVE.match(t)) and len(t) <= 14


def same_as_spoken(heard: str, spoken: str) -> bool:
    """True when an 'utterance' is really our own TTS coming back through the room (echo)."""
    h, s = norm(heard), norm(spoken)
    if len(h) < 4 or not s:          # "네", "응" are real answers even if we said them too
        return False
    if h in s:
        return True
    from difflib import SequenceMatcher
    m = SequenceMatcher(None, h, s).find_longest_match(0, len(h), 0, len(s))
    return m.size >= max(4, int(len(h) * 0.6))


# what the user said over our speech: keep talking (backchannel), stop (and wait), or stop and answer it
_BACKCHANNEL = {"응", "어", "엉", "웅", "네", "예", "넵", "그래", "그래요", "그렇구나", "그렇군", "그렇네", "그치", "그렇지",
                "맞아", "맞아요", "맞네", "오", "와", "우와", "아", "아하", "음", "흠", "으음", "헐", "대박", "좋아", "좋다",
                "좋네", "좋네요", "괜찮네", "괜찮다", "멋지다", "신기하다", "재밌네", "맛있겠다", "알겠어", "알겠어요",
                "알았어", "오케이", "ok", "okay", "굿", "ㅋㅋ", "하하", "호오", "오호", "그래서", "진짜", "정말", "그렇게"}
_MODIFIER = {"거기", "그거", "이거", "저거", "완전", "되게", "너무", "진짜", "정말", "엄청", "꽤", "오", "아", "와", "음", "요"}
_STOP = re.compile(r"^(잠깐|잠깐만|잠시만|잠깐만요|잠시만요|그만|그만해|그만해요|그만해줘|멈춰|멈춰봐|스톱|stop|됐어|됐어요|"
                   r"이제\s?됐어|조용|조용히\s?해|조용히해|쉿|중지|알았어\s?그만|알겠어\s?그만|됐고|아\s?잠깐|어\s?잠깐|"
                   r"그만\s?말해|말\s?그만)$", re.I)
_STOP_WORD = re.compile(r"^(잠깐|잠시만|그만|멈춰|멈추|멈춰라|스톱|stop|됐|조용|쉿|중지|중단|취소|닥쳐|그만둬|스탑)", re.I)
_STOP_FILLER = {"좀", "제발", "이제", "일단", "아", "어", "야", "헤르메스", "그냥", "봐", "해", "하라고", "라고",
                "말", "말고", "요", "얘기", "말하지", "마", "하지", "됐다고", "그만하라고", "멈추라고", "있어", "했잖아",
                "했지", "했는데", "했어", "하라니까", "라니까", "빨리", "당장", "지금"}
_QUESTIONISH = re.compile(r"(\?|뭐|뭔|어디|언제|얼마|왜|어떻게|어때|누구|몇|있어|있나|없어|알려|해줘|해 줘|찾아|말고|아니|"
                          r"다시|근데|그런데|그럼|틀렸|잘못)")


# not 멈춰/취소/중지: '음악 멈춰 줘', '예약 취소해 줘' are requests (plain '멈춰'/'취소' is still a stop via _STOP)
_STRONG_STOP = re.compile(r"(그만|때려\s?치|때려\s?쳐|때를\s?치|집어\s?치|관둬|관두라|하지\s?마|닥쳐|스톱|스탑|조용히)")
_ACTION_REQUEST = re.compile(r"(열어|켜\s?줘|켜|틀어|찾아|검색|알려|보여|띄워|재생|닫아|꺼\s?줘|바꿔|들어가|보내|적어|써\s?줘|해\s?줘)")


def is_stop_request(text: str) -> bool:
    """'그만해 그만해 때려쳐', '그만 하라고 시간이 이렇게 지났는데 (욕) 못하는 게 말이 되냐 그만해' -> stop, never a new
    request for Hermes (03:53-03:55: each of these went to Hermes as a request and started another long wait).
    A stop word with no other action in it; '그만 찾고 유튜브 열어 줘' is still a request."""
    t = _SWEAR.sub(" ", text or "")
    if not _STRONG_STOP.search(t):
        return False
    rest = _STRONG_STOP.sub(" ", t)
    rest = re.sub(r"(그만\s?)?(해\s?줘|하라고|하라니까|해라|해)", " ", rest)
    return not _ACTION_REQUEST.search(rest)


_REPLY_START = re.compile(r"^(아니|아뇨|응|어|네|예|그래|좋아|싫어|됐어|계속|다음|더|다시|그만|잠깐|괜찮|오케이|ok|yes|no)",
                          re.I)


def is_reply_like(text: str) -> bool:
    """A short answer or command: '계속', '계속 하라고', '응', '아니 그거 말고', '메모장 열어 줘'. Used to keep a short
    phrase the speaker check was unsure about; TV lines rarely look like this."""
    if not text:
        return False
    cleaned = clean_utterance(fix_asr(text))
    n = norm(cleaned)
    if not n or len(n) > 20:
        return False
    if re.search(r"(습니다|입니다|여러분|하겠습|드리겠)", cleaned) and not quick_pc_command(cleaned):
        return False                                    # a newsreader's '네 알겠습니다, 다음 소식입니다'
    return bool(is_more_command(cleaned) or followup_kind(cleaned) or is_yes(cleaned) or is_end_command(cleaned)
                or is_stop_request(cleaned) or _REPLY_START.match(n) or quick_pc_command(cleaned))


_TO_US = re.compile(r"(너|니가|네가|너가|헤르메스|티비|tv|텔레비|말고|아니라|틀렸|잘못|그게\s?아니|다시\s?(해|말|찾)|"
                    r"끊지|멈춰|그만|잠깐|계속|더\s?자세히)", re.I)
_POLITE_CLAUSE_END = re.compile(r"(요|습니다|니다|세요|죠)[.?!]*$")


_CORRECTION_WORDS = re.compile(r"(아니|말고|아니라|아니고|틀렸|잘못|다시|그게\s?아니|그거\s?말고|취소|바꿔서|대신)")


_NOT_CALLED = re.compile(r"(안\s?불렀|부르지\s?(도\s?)?않았|부르지도\s?않|부른\s?적\s?(이\s?)?없|안\s?부른|"
                         r"(티비|tv|텔레비)\s?소리(야|라고|잖아|였|라니까|를\s?왜|에\s?(왜|반응))|"
                         r"(티비|tv|텔레비)(에|소리에)\s?(또\s?|왜\s?)*반응|왜\s?(또\s?)?나(옴|와\b|왔|오냐|오는)|"
                         r"(티비|tv|텔레비)\s?(소리|수리)(를|에|는|도)?\s?(왜\s?|자꾸\s?|또\s?)*(받아들|반응|대답|답하|듣))", re.I)


# The user's "you got it wrong" reactions: '그만그만그만', '멈춰멈춰', '아니아니아니', '아냐아냐', '그게 아니라'.
# Alone (no new content after them) they mean: stop, you misheard or are off track, listen to me again.
_OOPS_UNIT = (r"그만해?|그만하라고|멈춰(?:봐|라)?|멈추라고|스톱|스탑|아니야?|아냐|아니요|아뇨|아니라고|아니라니까|"
              r"잠깐만?|잠시만|그게아니라|그게아니고|그거아니야|그거아니라고|그거말고|틀렸어|틀렸다고|야|아|어|으|좀|"
              r"됐어|아이|아니그게")
_OOPS = re.compile(rf"(?:{_OOPS_UNIT})+")
_OOPS_STRONG = re.compile(r"(그게아니|그거아니|그거말고|아니라고|아니라니까|틀렸)")


def is_oops_reaction(text: str) -> bool:
    t = re.sub(r"[^가-힣a-z]", "", (text or "").lower())
    if not t or not _OOPS.fullmatch(t):
        return False
    units = re.findall(rf"(?:{_OOPS_UNIT})", t)
    core = [u for u in units if u not in ("야", "아", "어", "으", "좀", "아이")]
    # one '아니' is an answer ('열까요?' - '아니'); two or more, or '그게 아니라', is the reaction
    return len(core) >= 2 or bool(_OOPS_STRONG.search(t))


_RESTATE_STOP = {"좀", "줘", "해줘", "해줘봐", "해", "봐", "하라니까", "하라고", "하니까", "라니까", "이거", "그거", "지금",
                 "빨리", "제발", "다시", "그러니까", "아니", "아니라", "내가", "말이야", "말한", "거", "것"}
_INSIST = re.compile(r"(하라니까|하라고|라니까|했잖아|말했잖아|하니까$|하니까\.?$)")


def is_restatement(prev: str, new: str) -> bool:
    """The user says the same request again because we got it wrong or took too long: '응급증 시 브리핑 좀 해줘봐'
    -> '미국 증시 브리핑을 하니까'. Shares a content word (2+ syllables, not a filler) or reads mostly the same."""
    import difflib
    a, b = clean_utterance(fix_asr(prev or "")), clean_utterance(fix_asr(new or ""))
    if not norm(a) or not norm(b):
        return False

    def words(t: str) -> set[str]:
        out = set()
        for w in re.findall(r"[가-힣A-Za-z0-9]+", t):
            w = re.sub(r"(을|를|이|가|은|는|도|에|에서|으로|로|의|좀)$", "", w)
            if len(w) >= 2 and w not in _RESTATE_STOP:
                out.add(w.lower())
        return out

    common = words(a) & words(b)
    ratio = difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
    return bool(common) and (ratio >= 0.35 or bool(_INSIST.search(b)) or len(common) >= 2) or ratio >= 0.6


def is_not_called(text: str) -> bool:
    """'안 불렀다고', '부르지도 않았는데 왜 나와', '그건 티비 소리라고' (20:21-20:50: four of these went to Hermes as
    requests and became endless background jobs). The app answers them itself and goes quiet."""
    return bool(_NOT_CALLED.search(clean_utterance(fix_asr(text or ""))))


_TV_ASIDE = re.compile(r"(그건\s?|저건\s?|이건\s?)?(티비|tv|텔레비전?)\s?(소리|수리)\S*\s*((는|를|에|은|도)\s*)?"
                       r"((듣지|반응하지|대답하지|답하지|신경\s?쓰지)\s?(말고|마|마라|말라고|말라니까)?)?", re.I)


def request_in_not_called(text: str) -> str:
    """19:59 '미국 증시 오늘 소식을 브리핑 해보라고 TV 소리 듣지 말고' read as 'we weren't called' and the request
    was dropped. Remove the TV aside; what is left, if it is a request of its own, is the user's real request."""
    t = clean_utterance(fix_asr(text or ""))
    rest = _TV_ASIDE.sub(" ", t)
    rest = _NOT_CALLED.sub(" ", rest)
    rest = re.sub(r"(내가\s?(물어본|말한)\s?(거야|거라고|건데))", " ", rest)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.")
    asks = _ACTION_REQUEST.search(rest) or re.search(r"(브리핑|요약|정리해|말해|얘기해)", rest)
    return rest if asks and len(norm(rest)) >= 6 and looks_like_request(rest) and not is_stop_request(rest) else ""


def is_tv_like(text: str) -> bool:
    """Polite-only lines not said to us ('…장군에게 꿈을 꾸셨습니다', '…그렇다고요'): TV dialogue, not a request."""
    cleaned = clean_utterance(fix_asr(text or ""))
    clauses = [c for c in re.split(r"(?<=[.?!])\s+", cleaned) if norm(c)]
    return bool(clauses) and all(_POLITE_CLAUSE_END.search(c) for c in clauses) and \
        not _ACTION_REQ.search(cleaned) and not re.search(r"(너|니가|네가|헤르메스)", cleaned) and \
        not re.search(r"(주세요|줄래요|주실래요|주시겠어요|추천|알려|찾아|보여|열어|틀어|꺼|닫아|켜|얼마|어때|뭐예요|뭔가요)",
                      cleaned)                          # a polite REQUEST to us ('추천 좀 해 주세요') still counts


_QUESTION = re.compile(r"(\?|？|뭐|뭘|무엇|어디|언제|왜|어떻게|어때|얼마|누구|몇|무슨|어느|있어|없어|있나|없나|있니|"
                       r"할까|볼까|될까|되나|돼\b|맞아|아니\?|알아\?|알고\s?있|아니$|냐|니$|나요|까요)")
_STATEMENT_TO_US = re.compile(r"(좋아|싫어|고마워|됐어|알겠어|그래|잘했어|별로|최고|대박|맞아|아니야|틀렸|이상해|안\s?돼|"
                              r"계속|다음|그만|잠깐|기억해|잊어|저장해|해\s?봐|하자|보자|가자)")


def looks_like_request(text: str) -> bool:
    """Worth sending to Hermes: a question, a command, words to us, or a short reaction to its answer.
    A dangling statement ('내 내가 봉쇄했는데', 04:30) or TV narration is not."""
    cleaned = clean_utterance(fix_asr(text or ""))
    if not norm(cleaned):
        return False
    return bool(is_directed_at_us(cleaned) or _QUESTION.search(cleaned) or _STATEMENT_TO_US.search(cleaned)
                or _ACTION_REQ.search(cleaned) or quick_pc_command(cleaned))


def is_correction(text: str) -> bool:
    """A correction of the request in progress ('아니 광안리 쪽으로', '그거 말고 나스닥 기준으로'): it replaces the
    running request, unlike a new, unrelated one which may run alongside it."""
    return bool(_CORRECTION_WORDS.search(clean_utterance(fix_asr(text or ""))))


_COMPLAINT = re.compile(r"(왜\s?(?:답|대답|말|응답)\s?(?:을\s?)?안|답\s?안\s?하|대답\s?안\s?하|대답\s?(?:해|좀)|무시|도망|"
                        r"못\s?들었|안\s?들려|듣고\s?있|내\s?말|물어\s?봤|물어\s?본|씹|딴\s?소리|엉뚱|느려|빨리\s?(?:해|좀))")


def is_directed_at_us(text: str) -> bool:
    """Said to the assistant: a command, a correction, a stop, or words addressing it. TV dialogue in a voice like
    the user's ('가축이라서 그렇다고요', '그냥 궁금해서 뭔가 다른가 해서…') is none of these."""
    cleaned = clean_utterance(fix_asr(text or ""))
    if not norm(cleaned):
        return False
    if is_stop_request(cleaned) or quick_pc_command(cleaned) or is_more_command(cleaned) or followup_kind(cleaned):
        return True
    if _TO_US.search(cleaned):
        return True
    # complaints about how we respond are said to us: '물어본데 왜 답안하고 도망가' (07:53, dropped as TV -> the user quit)
    if is_pushback(cleaned) or _COMPLAINT.search(cleaned):
        return True
    clauses = [c for c in re.split(r"(?<=[.?!])\s+", cleaned) if norm(c)]
    if clauses and all(_POLITE_CLAUSE_END.search(c) for c in clauses):
        return False                                  # the user talks to us in banmal; polite lines are the TV's
    # a banmal question about what we just said: '거기 주차 돼?', '그럼 얼마야?', '그거 맞아?'
    if re.search(r"(돼|있어|없어|어때|뭐야|얼마야|얼마|맞아|해|나|냐|니|지|래)\s*[?？]\s*$", cleaned) and \
            not _POLITE_CLAUSE_END.search(clauses[-1] if clauses else cleaned):
        return True
    return bool(_ACTION_REQ.search(cleaned))


_TAIL_STOP = re.compile(r"(그만|그만해|그만해요|그만하라고|그만하라니까|멈춰|멈춰요|멈춰봐|멈추라고|스톱|스탑|조용히?\s?해?|"
                        r"닥쳐|중지|됐어|됐다고)$")


def tail_stop(text: str) -> bool:
    """The phrase ENDS on a stop said at least twice, or once after only short words ('어? 됐다 자 멈춰 멈춰',
    '그건 아니고 그만해 그만해'), and asks for nothing else: stop. '음악 멈춰 줘' / '그만 찾고 유튜브 열어' are requests."""
    words = [w for w in re.sub(r"[.,!?~…]+", " ", text or "").split() if w]
    if not words or not _TAIL_STOP.fullmatch(words[-1]) or _ACTION_REQUEST.search(" ".join(words)):
        return False
    stops = sum(bool(_TAIL_STOP.fullmatch(w) or _STOP_WORD.match(w)) for w in words)
    return stops >= 2 or len(words) <= 4


def barge_intent(text: str) -> str:
    """'ignore' (nothing usable) | 'continue' (a backchannel: '응', '오 좋다') | 'stop' ('잠깐', '그만')
    | 'interrupt' (a correction, question or new request: stop and answer it)."""
    t = re.sub(r"[.,!~…]+", " ", text or "").strip()
    if not norm(t):
        return "ignore"
    if is_stop_request(t):
        return "stop"
    compact = re.sub(r"\s+", " ", t).strip()
    if _STOP.match(compact.rstrip("요 ").strip() or compact):
        return "stop"
    words = [w.strip("?") for w in compact.split() if w.strip("?")]   # '그만해 멈추라고', '야 좀 멈춰 봐', '취소해'
    if any(_STOP_WORD.match(w) for w in words) and \
            all(_STOP_WORD.match(w) or w in _STOP_FILLER for w in words):
        return "stop"
    if tail_stop(compact):                   # 19:56 '어? 됐다. 자, 멈춰. 멈춰.' went to Hermes as a request
        return "stop"
    if _QUESTIONISH.search(compact):
        return "interrupt"
    if re.fullmatch(r"(응|네|넵|예|어|엉|웅|음|오|아)+요?", norm(compact)):     # '네네', '응응', '어어'
        return "continue"
    tokens = [re.sub(r"요$", "", w) or w for w in compact.split()]
    if len(tokens) <= 4 and all(w in _BACKCHANNEL or w in _MODIFIER for w in tokens) and \
            any(w in _BACKCHANNEL for w in tokens):
        return "continue"
    return "interrupt"


ESCALATE_PY = HERMES_HOME / "scripts" / "escalate.py"
ESCALATION_DEFAULTS = HERMES_HOME / "escalations" / "defaults.json"     # shared with Hermes' skill
BACKEND_KO = {"claude": "클로드 코드", "opencode": "오픈코드"}
MODEL_KO = {"fable": "페이블", "fable-5.2": "페이블 5.2", "opus": "오퍼스", "sonnet": "소네트", "haiku": "하이쿠",
            "argon": "아르곤", "carbon": "카본", "gemini-pro": "제미나이 프로", "flash": "플래시"}
PERMISSION_KO = {"plan": "분석만", "ask": "확인 후 실행", "auto": "알아서"}


def escalation_defaults() -> dict | None:
    try:
        d = json.loads(ESCALATION_DEFAULTS.read_text(encoding="utf-8"))
        return d if d.get("backend") and d.get("model") else None
    except (OSError, ValueError):
        return None


def set_escalation_defaults(backend: str | None = None, model: str | None = None,
                            permission: str | None = None, clear: bool = False) -> None:
    """Delegate to escalate.py so the file format and model validation live in one place."""
    args = ["--clear"] if clear else [a for k, v in (("--backend", backend), ("--model", model),
                                                       ("--permission", permission)) if v for a in (k, v)]
    py = pc.hermes_tool_python(HERMES_HOME)
    r = subprocess.run([str(py), str(ESCALATE_PY), "defaults", *args], capture_output=True, timeout=30,
                       creationflags=NO_WINDOW)
    log.info("escalation defaults %s -> rc %d %s", args, r.returncode, r.stdout.decode("utf-8", "replace")[:200])


_BACKEND_WORDS = [("오픈코드", "opencode"), ("opencode", "opencode"), ("클로드", "claude"), ("claude", "claude")]
_MODEL_WORDS = [("제미나이프로", "gemini-pro"), ("페이블", "fable"), ("fable", "fable"), ("오퍼스", "opus"),
                ("opus", "opus"), ("소네트", "sonnet"), ("소넷", "sonnet"), ("sonnet", "sonnet"), ("하이쿠", "haiku"),
                ("haiku", "haiku"), ("아르곤", "argon"), ("플래시", "flash"), ("카본", "carbon")]
_PERM_WORDS = [("분석만", "plan"), ("알아서", "auto"), ("확인", "ask")]
_GEMINI_ONLY = {"argon", "flash", "carbon", "gemini-pro"}       # these exist only through OpenCode


def escalation_default_command(text: str) -> tuple[str, dict | None] | None:
    """Spoken preset for error hand-over: ("set", {...}) | ("clear", None) | ("report", None) | None.
    Needs a 'default/from now on' word so "클로드한테 넘겨" (escalate now) is not mistaken for it."""
    t = text.replace(" ", "").lower()
    defaultish = re.search(r"(기본|디폴트|default|앞으로|항상|매번|자동으로)", t)
    errorish = re.search(r"(오류|에러|문제|상위모델|에스컬|넘겨|맡겨|해결|수정)", t)
    if not (defaultish and errorish):
        return None
    if re.search(r"(매번물어|묻게|물어봐|기본값(을)?(지워|삭제|해제|없애|취소)|디폴트(를)?(지워|삭제|해제|없애|취소))", t):
        return "clear", None
    backend = next((v for w, v in _BACKEND_WORDS if w in t), None)
    model = next((v for w, v in _MODEL_WORDS if w in t), None)
    perm = next((v for w, v in _PERM_WORDS if w in t), None)
    if not (backend or model or perm):
        return ("report", None) if re.search(r"(뭐|무엇|확인|어떻게|알려)", t) else None
    if model in _GEMINI_ONLY:
        backend = "opencode"
    return "set", {"backend": backend, "model": model, "permission": perm}


def service_up(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=2).read(64)
        return True
    except urllib.error.HTTPError:
        return True                                  # it answered (even 401/404 means it is running)
    except Exception:
        return False


_ERROR_EXPLANATIONS = [   # (pattern in the raw error, plain-language cause + what to do)
    (r"context (is )?too small|minimum_context",
     "주 모델인 스트라타가 잠깐 꺼져서 대체 모델로 넘어갔는데, 대체 모델의 대화 길이 설정이 작아서 헤르메스가 "
     "거절했어요. 스트라타가 다시 켜지면 해결되니 1분쯤 뒤에 다시 말해 주세요."),
    (r"401|unauthori[sz]ed|invalid api key|api key",
     "헤르메스 접속 키가 맞지 않아요. 헤르메스 설정의 키가 바뀐 것 같아요. 트레이에서 앱을 종료했다가 다시 켜 주세요."),
    (r"429|rate.?limit|too many requests",
     "요청이 한꺼번에 몰려서 잠깐 막혔어요. 조금 뒤에 다시 말해 주세요."),
    (r"blocked|deny rule|denied|forbidden",
     "보안 설정 때문에 그 명령은 실행이 막혀 있어요. 레지스트리 수정 같은 위험한 작업은 허용하지 않게 해 뒀어요. "
     "다른 방법으로 해 달라고 말해 주세요."),
    (r"timed? ?out|timeout",
     "헤르메스 응답이 너무 오래 걸려서 중간에 끊겼어요. 로컬 모델이 디스코드 같은 다른 요청을 처리하느라 바빴을 수 "
     "있어요. 잠시 후에 다시 말해 주세요."),
    (r"hex",
     "음성을 글자로 바꾸는 헥스가 응답하지 않아요. 헥스 받아쓰기를 동시에 쓰고 있었다면 잠깐 멈추고 다시 말해 주세요."),
]


def running_game() -> str | None:
    """Name of a running game (same rule as Strata_GameWatcher, which stops Strata to free VRAM for it)."""
    if not pc.IS_WIN:
        return pc.running_game()
    ps = (r"Get-Process | ? { $_.Path -match '(?i)\\steamapps\\common\\|^C:\\XboxGames\\|\\Epic Games\\' -and "
          r"$_.Path -notmatch '(?i)\\(Steamworks Shared|wallpaper_engine|Lossless Scaling|Soundpad|CrosshairX|"
          r"Minecraft Launcher|GameSave)\\' } | Select -First 1 -Expand Path")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=10,
                           creationflags=NO_WINDOW)
        path = r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return None
    if not path:
        return None
    m = re.search(r"(?i)\\(?:steamapps\\common|XboxGames|Epic Games)\\([^\\]+)", path)
    return m.group(1) if m else Path(path).stem


def game_pause_message(game: str) -> str:
    return (f"{game} 게임이 실행돼서, 그래픽 메모리를 비워 주려고 로컬 AI를 잠시 꺼 둘게요. "
            "게임을 끄면 자동으로 다시 켜지니까 그때 다시 불러 주세요.")


def explain_error(raw: object) -> str:
    """Turn an exception / raw error text into what happened, why, and what to do — never the raw message."""
    text = f"{type(raw).__name__}: {raw}" if isinstance(raw, BaseException) else str(raw)
    log.warning("explaining error to user: %s", text[:500])
    for pattern, explanation in _ERROR_EXPLANATIONS:
        if re.search(pattern, text, re.I):
            return explanation
    if not service_up("http://127.0.0.1:8642/health"):
        return ("헤르메스 게이트웨이가 꺼져 있어서 연결이 안 돼요. 감시 프로그램이 자동으로 다시 켜니까 1분쯤 뒤에 "
                "다시 불러 주세요.")
    if not service_up("http://127.0.0.1:8080/v1/models") and "strata" in str(CONFIG.get("voice_model") or "strata"):
        return ("로컬 모델 스트라타가 꺼져 있어요. 스트라타 켜 줘 라고 말하면 켤게요. 켜지는 데 1분쯤 걸려요.")
    if re.search(r"connection|refused|reset|10054|10061|remote end", text, re.I):
        return "헤르메스와의 연결이 중간에 끊겼어요. 서비스가 재시작되는 중이었을 수 있어요. 다시 한 번 말해 주세요."
    return ("작업 중에 예상하지 못한 오류가 났어요. 자세한 내용은 로그에 남겨 뒀어요. 필요하면 상위 모델에게 넘겨서 "
            "원인을 확인해 볼까요?")


_ERRORISH = re.compile(r"^\s*(❌|⚠️?|error\b|exception\b|traceback\b|api call failed)", re.I)


def _echo_like(clause: str, S: str) -> bool:
    """A sentence the ASR heard a bit differently from ours ('있긴 한데' -> '있지만데'): close to some stretch
    of what we said (best window of about its length)."""
    c = norm(clause)
    if len(c) < 10:                      # short ones only when said word for word ('확인해 볼게요'), never fuzzily:
        return len(c) >= 6 and c in S    # 'Paseo 열어 줘' must not look like 'Paseo가 있긴…'
    best = 0.0
    for L in (len(c), len(c) + 2, len(c) + 4):     # never a shorter window: a shared name alone is not an echo
        for i in range(0, max(1, len(S) - L + 1)):
            r = difflib.SequenceMatcher(None, c, S[i:i + L]).ratio()
            if r > best:
                best = r
                if best >= 0.65:
                    return True
    return False


def remove_echo(heard: str, spoken: str, min_block: int = 8) -> str:
    """Remove the parts of a phrase that are our own recent speech coming back through the TV, wherever they
    sit, keeping the user's words around them. 03:06-03:08: 'PASIO라는 앱은 여전히 찾을 수 없네요 … 그거 맞아
    그거 맞아 …' (our sentence + the user) and the filler '확인해 볼게요. 잠깐만.' went to Hermes as the user's
    words - one even made it check the PC's status.
    1) whole sentences that resemble what we said go; 2) in the rest, a word goes when most of its letters are
    inside a stretch of 8+ letters that also appears, in order, in what we said (shorter ones are often the
    user reusing our words: "컴퓨터 상태 말고…", "Paseo 열어 줘")."""
    S = norm(spoken)
    if not heard.strip() or not S:
        return heard
    parts = [c for c in re.split(r"(?<=[.?!])\s+", heard.strip()) if c]
    clauses = [c for c in parts if not _echo_like(c, S)]
    if len(clauses) < len(parts):        # the phrase had our echo in it: a short tail of ours goes too ('잠깐만')
        clauses = [c for c in clauses if not (len(norm(c)) <= 5 and norm(c) and norm(c) in S)]
    words = " ".join(clauses).split()
    h_chars, owner = [], []
    for wi, w in enumerate(words):
        for ch in norm(w):
            h_chars.append(ch)
            owner.append(wi)
    H = "".join(h_chars)
    if len(H) < min_block:
        return " ".join(words)
    covered = [0] * len(words)
    for blk in difflib.SequenceMatcher(None, H, S, autojunk=False).get_matching_blocks():
        if blk.size >= min_block:
            for i in range(blk.a, blk.a + blk.size):
                covered[owner[i]] += 1
    return " ".join(w for wi, w in enumerate(words) if not norm(w) or covered[wi] < 0.5 * len(norm(w)))


def strip_echo(heard: str, spoken: str) -> str:
    """Drop a leading fragment that is the very END of what we just said, caught before the user's reply
    ('…말해 주세요 수영구 맛집 추천해줘' -> '수영구 맛집 추천해줘'). Words the user merely repeats from the
    middle of our sentence ('근처 추천 장소 찾아보라니까') are kept: only a suffix of our speech counts."""
    end = norm(spoken)[-40:]
    words = heard.split()
    cut = 0
    for i in range(1, min(len(words), 6) + 1):
        prefix = norm(" ".join(words[:i]))
        if len(prefix) < 3:
            continue
        # the echo tail is our LAST words: the prefix must sit at the end of what we said
        if end.endswith(prefix) or (len(prefix) >= 4 and prefix in end[-(len(prefix) + 4):]):
            cut = i
    return " ".join(words[cut:]) if cut else heard


def asks_question(text: str) -> bool:
    tail = (text or "").strip()[-60:]
    return tail.endswith("?") or bool(re.search(r"(까요|나요|할래요|주세요|알려주세요)[.!]?$", tail))


# PC 문제 = 기기·기능 이름 + 고장 말 (둘 다 있어야). 하는 방법을 묻는 PC 작업도 넣는다.
PC_TOPIC = re.compile(r"(소리|스피커|이어폰|헤드셋|헤드폰|마이크|와이파이|와이 ?파이|인터넷|네트워크|랜선|유선|블루투스|프린터|"
                      r"화면|모니터|해상도|키보드|마우스|USB|usb|드라이버|업데이트|윈도우|컴퓨터|컴|PC|피시|노트북|게임|앱|"
                      r"프로그램|설치|스팀|디스크|용량|저장 ?공간|시계|시간|알림|그래픽|공유 ?폴더|부팅|브라우저|크롬|엣지|시작 ?프로그램)")
PC_FAULT = re.compile(r"(안 ?(돼|되|된|나|나와|나오|켜|먹|잡|들려|열려|떠|붙|연결)|못 ?(들|했|해|찾|잡)|먹히지|꺼져|꺼지|끊|느려|느리|버벅|렉|튕|멈춰|멈추|먹통|오류|에러|"
                      r"깜빡|늦어|늦게|빨라|이상해|이상하|고장|꽉 ?차|가득|틀려|틀리|인식|시끄러|작아|커서|안 ?맞)")
PC_HOWTO = re.compile(r"(고쳐|해결|최신 ?(버전)?인지|깔고 ?싶|설치하(고|려)|설치 ?방법|정리하고 ?싶|정리해 ?줘|어떻게 (깔|설치|정리|바꾸|설정))")
GUIDE_DONE = re.compile(r"(됐어|됐다|된다|되네|돼요|됐네|됐습니다|해결|고쳐졌|나온다|나와요|잘 ?돼|이제 ?(돼|되|잘))")
GUIDE_NOT = re.compile(r"(안 ?(돼|되|나)|아직|여전히|그대로|똑같)")


US_MARKET = re.compile(r"(미국\s?증시|미국\s?주식|미국\s?증권|미장|뉴욕\s?증시|나스닥|다우\s?(존스|지수)?|s&p|에스\s?앤\s?피|"
                       r"필라델피아\s?반도체)", re.I)


def us_market_request(text: str) -> bool:
    """'미국 증시 브리핑 해 줘', '나스닥 어때', '미장 소식' (not '삼성전자 주가')."""
    return bool(US_MARKET.search((text or "").split("[")[0]))


def market_cmd() -> str:
    if CONFIG.get("market_cmd"):
        return CONFIG["market_cmd"]
    script = WORKSPACE / "us_market_briefing.py"
    if pc.IS_WIN:   # the interpreter Hermes' own cron uses for this script (it has Pillow)
        py = next(iter(sorted((HERMES_HOME / "tools").glob("python-3*-win32-x64/python.exe"), reverse=True)), None)
        return f'"{py or "python"}" "{script}" --voice'
    return f"/usr/bin/python3 {script} --voice"


def pc_trouble(text: str) -> bool:
    t = (text or "").split("[")[0]
    return bool(PC_TOPIC.search(t) and (PC_FAULT.search(t) or PC_HOWTO.search(t)))


def guide_solved(text: str) -> bool:
    """'오 이제 된다', '됐어 고마워' 같은 짧은 해결 보고 (안 돼·아직 같은 말이 섞이면 아니다)."""
    t = (text or "").split("[")[0].strip()
    return len(t) <= 40 and bool(GUIDE_DONE.search(t)) and not GUIDE_NOT.search(t)


def guide_failed(text: str) -> bool:
    """'아직 안 돼', '그대로야' 같은 짧은 '안 됐다' 보고."""
    t = (text or "").split("[")[0].strip()
    return len(t) <= 40 and bool(re.search(r"(안 ?(돼|되|나|나와)|그대로|똑같|여전히|안 ?고쳐)", t))


def guide_list() -> str:
    """Hermes 스킬 폴더의 PC 가이드 목록 '- 이름: 설명' (늘 있는 ask-claude-new-guide는 맨 끝)."""
    root, rows, last = Path(CONFIG.get("guide_dir") or ""), [], ""
    for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        try:
            head = f.read_text(encoding="utf-8")[:1500]
        except OSError:
            continue
        plat = re.search(r"^platforms:\s*\[?([^\]\n]*)", head, re.M)   # shared folder: skip the other OS's guides
        if plat and plat.group(1).strip():
            names = {x.strip().strip("'\"").lower() for x in plat.group(1).split(",")}
            if ("windows" if pc.IS_WIN else "linux") not in names:
                continue
        n = re.search(r"^name:\s*(\S+)", head, re.M)
        d = re.search(r"^description:\s*(.+)$", head, re.M)
        line = f"- {n.group(1) if n else f.parent.name}: {d.group(1).strip() if d else ''}"
        if f.parent.name == "ask-claude-new-guide":
            last = line
        else:
            rows.append(line)
    return "\n".join(rows[-40:] + ([last] if last else []))


def _guide_files():
    """(SKILL.md path, its text) for the guides of this OS in the shared guide folder."""
    root = Path(CONFIG.get("guide_dir") or "")
    for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        plat = re.search(r"^platforms:\s*\[?([^\]\n]*)", text[:1500], re.M)
        if plat and plat.group(1).strip():
            names = {x.strip().strip("'\"").lower() for x in plat.group(1).split(",")}
            if ("windows" if pc.IS_WIN else "linux") not in names:
                continue
        yield f, text


def task_guides(request: str, limit: int = 2) -> list[tuple[str, str]]:
    """Guides written in advance for jobs the 9B can't do well on its own (2026-11-22): a guide whose
    'triggers:' regex matches the request is handed over whole, so the 9B follows it without having to find
    and open it first (one tool call = one more prompt read). [(name, body)]"""
    head, out = (request or "").split("[")[0], []
    for f, text in _guide_files():
        m = re.search(r"^triggers:\s*(.+)$", text[:1500], re.M)
        if not m:
            continue
        try:
            if not re.search(m.group(1).strip().strip("'\""), head, re.I):
                continue
        except re.error as e:
            log.warning("guide %s: bad triggers: %s", f.parent.name, e)
            continue
        body = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()
        out.append((f.parent.name, body[:CONFIG.get("task_guide_max_chars", 2000)]))
        if len(out) >= limit:
            break
    return out


def guide_cli(*args: str) -> str:
    """new-model의 guide_server.py를 명령으로 부른다(--pending / --result). 실패하면 빈 문자열."""
    py, srv = CONFIG.get("guide_python"), CONFIG.get("guide_server")
    if not (py and srv and Path(py).exists() and Path(srv).exists()):
        return ""
    try:
        r = subprocess.run([py, "-X", "utf8", srv, *args], capture_output=True, text=True, encoding="utf-8",
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return (r.stdout or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("guide_server %s failed: %s", args[:1], e)
        return ""


# ── UI: tray icon + status bubble ────────────────────────────────────────────────────────────
def tray_image(color) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=color)
    d.rounded_rectangle((25, 14, 39, 40), radius=7, fill="white")      # mic
    d.arc((19, 24, 45, 48), 0, 180, fill="white", width=4)
    d.line((32, 48, 32, 54), fill="white", width=4)
    return img


class Bubble:
    """Two bubbles: '나' (the input channel: what it is doing with the user's voice + what it heard) above
    'Hermes' (the app's state + what it said). Drag either one to move both; tray › 말풍선 위치 for corners."""
    W, GAP = 390, 6
    BG = {"user": "#1d2a24", "app": "#1f2229"}

    def __init__(self, app: HermesVoice) -> None:
        self.app = app
        self.root = tk.Tk(className="HermesVoice")
        self.root.withdraw()
        self.FONT = pc.ui_font()                         # Malgun Gothic on Windows, a Hangul font on Linux
        self.scale = pc.apply_tk_scale(self.root, CONFIG)   # Omarchy/Hyprland HiDPI (XWayland zero scaling)
        if self.scale != 1.0:
            self.W, self.GAP = int(self.W * self.scale), int(self.GAP * self.scale)
        self.panes: dict[str, dict] = {}
        for key, title in (("user", "🙂 나 — 👂 듣고 있어요"), ("app", STATE_LABEL[IDLE])):
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True, "-alpha", 0.97)
            pc.no_focus(win)                             # on top, but never takes focus from the user's window
            win.configure(bg=self.BG[key])
            head = tk.Label(win, text=title, font=(self.FONT, 11, "bold"), fg="white", bg=self.BG[key],
                            anchor="w")
            head.pack(fill="x", padx=12, pady=(8, 2))
            # A scrolling text box, not a label: the label kept 3 lines of 300 chars and long answers were cut off.
            # The whole conversation stays (last 50 entries), newest at the bottom, mouse wheel scrolls back.
            frame = tk.Frame(win, bg=self.BG[key])
            frame.pack(fill="both", expand=True, padx=(12, 4), pady=(0, 8))
            body = tk.Text(frame, font=(self.FONT, 10), fg="#d6d9e0", bg=self.BG[key], wrap="word",
                           height=1, width=1, borderwidth=0, highlightthickness=0, padx=0, pady=0, cursor="arrow",
                           insertwidth=0, selectbackground="#3a4250", spacing1=1, spacing3=4)
            # a thin bar in the bubble's own colours (the native Windows scrollbar was a bright grey block)
            bar = ttk.Scrollbar(frame, orient="vertical", command=body.yview, style=self.bar_style(key))
            body.configure(yscrollcommand=lambda lo, hi, b=bar: self.on_scroll(b, lo, hi))
            body.pack(side="left", fill="both", expand=True)
            body.tag_configure("old", foreground="#9aa0aa")
            body.configure(state="disabled")
            for w in (win, head):
                w.bind("<ButtonPress-1>", self.drag_start)
                w.bind("<B1-Motion>", self.drag_move)
                w.bind("<ButtonRelease-1>", self.drag_end)
            self.panes[key] = {"win": win, "head": head, "body": body, "bar": bar, "entries": [],
                               "max_lines": 5 if key == "user" else 12}
        # top pane: Hermes requests in flight - what each is doing right now, so '진행 중이에요' can be checked
        jwin = tk.Toplevel(self.root)
        jwin.overrideredirect(True)
        jwin.attributes("-topmost", True, "-alpha", 0.97)
        pc.no_focus(jwin)
        jwin.configure(bg=self.JOB_BG)
        jhead = tk.Label(jwin, text="⏳ 진행 중인 작업", font=(self.FONT, 10, "bold"), fg="#e8e2ff",
                         bg=self.JOB_BG, anchor="w")
        jhead.pack(fill="x", padx=12, pady=(7, 1))
        jbody = tk.Label(jwin, text="", font=(self.FONT, 9), fg="#cfc9e6", bg=self.JOB_BG, justify="left",
                         anchor="w", wraplength=self.W - 28)
        jbody.pack(fill="x", padx=12, pady=(0, 7))
        for w in (jwin, jhead, jbody):
            w.bind("<ButtonPress-1>", self.drag_start)
            w.bind("<B1-Motion>", self.drag_move)
            w.bind("<ButtonRelease-1>", self.drag_end)
        jwin.withdraw()
        self.job = {"win": jwin, "head": jhead, "body": jbody, "visible": False}
        self.drag: tuple[int, int] | None = None
        self.drag_xy: tuple[int, int] | None = None
        self.hide_at = 0.0
        self.enabled = True
        self.shown = False
        self.icon = None
        self.cfg_mtime = config_mtime()
        self.ticks = 0
        self.place()
        self.show(False)
        self.root.after(100, self.poll)

    JOB_BG = "#25222f"

    def show(self, on: bool) -> None:
        self.shown = on
        for p in self.panes.values():
            (p["win"].deiconify if on else p["win"].withdraw)()
        if on and self.job["visible"]:
            self.job["win"].deiconify()
        elif not on:
            self.job["win"].withdraw()

    def update_jobs(self) -> None:
        """The top pane: each request in flight with elapsed time, what it is doing, tools used, how long since
        the last sign of life, and the tail of the answer being written ('아직 답을 쓰기 시작하지 않았어요' if none)."""
        now = time.time()
        if getattr(self.app, "state", None) == IDLE and getattr(self.app, "jobs", None):
            # the conversation is over: nothing may linger in the panel (20:22: it stayed after '나갈게요')
            jobs = []
        else:
            jobs = [j for j in list(self.app.jobs) if not j.announced and not j.cancelled][-3:]
        if not jobs:
            if self.job["visible"]:
                self.job["visible"] = False
                self.job["win"].withdraw()
                self.place()
            return
        lines = []
        for j in jobs:
            age, idle = int(now - j.t0), int(now - j.last)
            when = f"{age // 60}분 {age % 60}초" if age >= 60 else f"{age}초"
            label = short_request(j.label)
            label = label if len(label) <= 20 else label[:20].rstrip() + "…"
            lines.append(f"{'✅' if j.finished else '⏳'} {label} · {when}"
                         + (" · 백그라운드" if j.background and not j.finished else ""))
            if j.finished:
                lines.append("    답이 준비됐어요 — 말이 끝나면 바로 알려 드릴게요")
                continue
            lines.append(f"    {j.status} · 도구 {j.tool_calls}번 · 마지막 활동 {idle}초 전")
            preview = re.sub(r"\s+", " ", cut_tool_markup(j.text).split(TIDY_MARK)[0]).strip()
            preview = re.sub(rf"^{TIDY_MARK}.*?(?=\S)", "", preview)
            lines.append(f"    ✍️ …{preview[-30:]}" if preview else "    (아직 답을 쓰기 시작하지 않았어요)")
            if idle >= 45:
                lines.append(f"    ⚠️ {idle}초째 아무 진행이 없어요")
        self.job["head"].config(text=f"⏳ 진행 중인 작업 {len(jobs)}개" if len(jobs) > 1 else "⏳ 진행 중인 작업")
        self.job["body"].config(text="\n".join(lines))
        if not self.job["visible"]:
            self.job["visible"] = True
            if self.enabled:
                self.show(True)
                self.job["win"].deiconify()
        self.hide_at = 0                                  # keep the bubbles up while work is in flight
        if not self.drag:
            self.place()

    def origin(self, hu: int, ha: int, hj: int = 0) -> tuple[int, int]:
        ox, oy, sw, sh = pc.screen_area(self.root)       # Hyprland: the focused monitor below Waybar
        m = int(16 * getattr(self, "scale", 1.0))
        total = (hj + self.GAP if hj else 0) + hu + self.GAP + ha
        if self.drag_xy:
            x, y = self.drag_xy
        elif CONFIG.get("bubble_corner") == "custom" and CONFIG.get("bubble_xy"):
            x, y = CONFIG["bubble_xy"]
        else:
            corner = CONFIG.get("bubble_corner") or "right-center"
            x = ox + (m if "left" in corner else sw - self.W - m)
            # 64 px kept free at the bottom for the Windows taskbar; Hyprland's area already excludes the bar
            if corner.endswith("center"):
                y = oy + (sh - total) // 2
            else:
                y = oy + (m if "top" in corner else sh - total - (m if pc.IS_HYPRLAND else 64))
            return max(ox, min(int(x), ox + sw - self.W)), max(oy, min(int(y), oy + sh - total))
        sw_all, sh_all = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        return max(0, min(int(x), sw_all - self.W)), max(0, min(int(y), sh_all - total))   # never off-screen

    def place(self) -> None:
        u, a, j = self.panes["user"]["win"], self.panes["app"]["win"], self.job["win"]
        u.update_idletasks()
        a.update_idletasks()
        hu, ha = max(u.winfo_reqheight(), 40), max(a.winfo_reqheight(), 40)
        hj = 0
        if self.job["visible"]:
            j.update_idletasks()
            hj = max(j.winfo_reqheight(), 30)
        x, y = self.origin(hu, ha, hj)                   # top-left of the whole stack
        if hj:
            j.geometry(f"{self.W}x{hj}+{x}+{y}")
            y += hj + self.GAP
        u.geometry(f"{self.W}x{hu}+{x}+{y}")
        a.geometry(f"{self.W}x{ha}+{x}+{y + hu + self.GAP}")

    def drag_start(self, ev) -> None:
        top = self.job["win"] if self.job["visible"] else self.panes["user"]["win"]
        self.drag = (ev.x_root - top.winfo_x(), ev.y_root - top.winfo_y())

    def drag_move(self, ev) -> None:
        if self.drag:
            self.drag_xy = (ev.x_root - self.drag[0], ev.y_root - self.drag[1])
            self.place()

    def drag_end(self, _ev) -> None:
        if self.drag and self.drag_xy:
            save_settings(bubble_corner="custom", bubble_xy=list(self.drag_xy))
            self.cfg_mtime = config_mtime()
        self.drag = self.drag_xy = None

    def set_corner(self, corner: str) -> None:
        save_settings(bubble_corner=corner)
        self.cfg_mtime = config_mtime()
        self.root.after(0, self.place)

    THUMB = {"user": ("#3d5a4c", "#4f7563"), "app": ("#3b4150", "#4d5568")}   # (normal, hover)

    def bar_style(self, key: str) -> str:
        """A flat, arrow-less ttk scrollbar: trough = bubble background, thumb a shade lighter."""
        st = ttk.Style(self.root)
        if st.theme_use() != "clam":
            st.theme_use("clam")                          # the only built-in theme that honours these colours
        name = f"{key}.Bubble.Vertical.TScrollbar"
        st.layout(name, [("Vertical.Scrollbar.trough",
                          {"children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
                           "sticky": "ns"})])
        normal, hover = self.THUMB[key]
        st.configure(name, troughcolor=self.BG[key], background=normal, bordercolor=self.BG[key],
                     lightcolor=normal, darkcolor=normal, relief="flat", borderwidth=0, width=6, gripcount=0)
        st.map(name, background=[("active", hover), ("pressed", hover)],
               lightcolor=[("active", hover)], darkcolor=[("active", hover)])
        return name

    @staticmethod
    def on_scroll(bar, lo: str, hi: str) -> None:
        """Show the scrollbar only when there is more than fits."""
        bar.set(lo, hi)
        if float(lo) <= 0.0 and float(hi) >= 1.0:
            bar.pack_forget()
        elif not bar.winfo_ismapped():
            bar.pack(side="right", fill="y")

    def render(self, key: str) -> None:
        p = self.panes[key]
        body = p["body"]
        body.configure(state="normal")
        body.delete("1.0", "end")
        for i, entry in enumerate(p["entries"]):
            body.insert("end", ("\n" if i else "") + entry, () if i == len(p["entries"]) - 1 else ("old",))
        body.configure(state="disabled")
        body.update_idletasks()
        if body.winfo_width() < 50:                       # not laid out yet: every char would count as a line
            self.root.after(80, lambda k=key: self.render(k))
            return
        try:                                              # grow with the text up to max_lines, then scroll
            lines = body.count("1.0", "end", "displaylines")
            lines = (lines[0] if isinstance(lines, tuple) else lines) or 1
        except tk.TclError:
            lines = len(p["entries"]) or 1
        body.configure(height=max(1, min(lines, p["max_lines"])))
        if not self.drag:
            self.place()
        # scroll to the newest line AFTER the new height and window size are laid out (see('end') right after
        # changing the height left the view at the top)
        body.yview_moveto(1.0)
        self.root.after_idle(lambda b=body: b.yview_moveto(1.0))
        self.root.after(60, lambda b=body: b.yview_moveto(1.0))

    def add_line(self, key: str, text: str) -> None:
        p = self.panes[key]
        p["entries"] = (p["entries"] + [text])[-50:]
        self.render(key)

    def replace_last_line(self, key: str, text: str) -> None:
        p = self.panes[key]
        if not p["entries"]:
            return self.add_line(key, text)
        p["entries"][-1] = text
        self.render(key)

    def poll(self) -> None:
        try:
            while True:
                kind, a, b = self.app.ui_q.get_nowait()
                if kind == "state":
                    self.panes["app"]["head"].config(text="🤖 Hermes — " + (b or STATE_LABEL[a]),
                                                     fg="#%02x%02x%02x" % STATE_COLOR[a] if a != IDLE else "white")
                    if self.icon:
                        self.icon.icon = tray_image(STATE_COLOR[a])
                        try:
                            self.icon.title = f"Hermes Voice — {STATE_LABEL[a]}"
                        except UnicodeError:           # pystray's plain-X11 backend takes Latin-1 titles only
                            self.icon.title = "Hermes Voice"
                    if a == IDLE:
                        self.hide_at = time.time() + 6
                    else:
                        self.hide_at = 0
                        if self.enabled:
                            self.show(True)
                elif kind == "input":
                    self.panes["user"]["head"].config(text="🙂 나 — " + a)
                elif kind == "line":
                    self.add_line("user" if a == "나" else "app", b if a in ("나", "Hermes") else f"{a}: {b}")
                elif kind == "edit_line":                    # the tidied request replaces what was heard
                    self.replace_last_line("user" if a == "나" else "app", b)
                if not self.drag:
                    self.place()
        except queue.Empty:
            pass
        if self.ticks % 5 == 0:                          # the job pane: twice a second (elapsed, last activity)
            try:
                self.update_jobs()
            except Exception:
                log.exception("job pane update failed")
        if self.hide_at and time.time() > self.hide_at and not self.job["visible"]:
            self.show(False)
            self.hide_at = 0
        self.ticks += 1
        if self.ticks % 20 == 0 and config_mtime() != self.cfg_mtime:   # settings panel saved: apply live
            self.cfg_mtime = config_mtime()
            reload_config()
            if self.icon:
                self.icon.update_menu()
            self.place()
        self.root.after(100, self.poll)


STRATA_CONTROL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Strata" / "Strata_Control.ps1"
_STRATA_WORD = r"(스트라타|스트래타|strata|로컬\s?서버)"


def strata_control(action: str, timeout: int = 180) -> str:
    """Strata_Control.ps1 -Action on|off|status|auto: Strata is turned on and off by hand (the game watcher no
    longer restarts it on its own while the mode is 'manual').
    Linux: config 'strata_control_cmd' (e.g. ["systemctl", "--user"] style wrapper script taking the action as
    its last argument, printing 'running=yes' for status); without it Strata control is not available."""
    if not pc.IS_WIN:
        cmd = CONFIG.get("strata_control_cmd")
        if not cmd:
            return "unsupported on this platform"
        try:
            r = subprocess.run([*cmd, action], capture_output=True, timeout=timeout)
            return r.stdout.decode("utf-8", "replace").strip()
        except Exception as exc:
            log.exception("strata control %s failed", action)
            return f"error {exc}"
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STRATA_CONTROL),
                            "-Action", action], capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception as exc:
        log.exception("strata control %s failed", action)
        return f"error {exc}"


def strata_running() -> bool:
    return "running=yes" in strata_control("status", timeout=30)


def strata_command(text: str) -> str | None:
    """'스트라타 켜 줘' -> on, '스트라타 꺼' -> off, '스트라타 켜져 있어?' -> status, '스트라타 자동으로' -> auto."""
    t = (text or "").replace(" ", "").lower()
    if not re.search(_STRATA_WORD.replace(r"\s?", ""), t):
        return None
    if re.search(r"(자동|알아서)", t):
        return "auto"
    if re.search(r"(켜져|꺼져|상태|돌아가|살아있|떠있|어때|있어\?|있나|있냐)", t) and not re.search(r"(켜줘|꺼줘|켜라|꺼라)", t):
        return "status"
    if re.search(r"(꺼|끄|멈춰|중지|내려|종료|닫아)", t):
        return "off"
    if re.search(r"(켜|시작|실행|띄워|올려|돌려)", t):
        return "on"
    return None


def escalation_menu() -> pystray.Menu:
    """Tray submenu for the error hand-over preset (shared with Hermes via escalations\\defaults.json)."""
    presets = [("claude", "fable"), ("claude", "opus"), ("claude", "sonnet"), ("claude", "haiku"),
               ("opencode", "opus"), ("opencode", "argon"), ("opencode", "flash")]

    def is_preset(b, m):
        return lambda _i: (escalation_defaults() or {}).get("backend") == b and \
                          (escalation_defaults() or {}).get("model") == m

    def is_perm(p):
        return lambda _i: (escalation_defaults() or {}).get("permission") == p

    items = [pystray.MenuItem("매번 묻기", lambda i, _: set_escalation_defaults(clear=True),
                              checked=lambda _i: escalation_defaults() is None, radio=True)]
    items += [pystray.MenuItem(f"{BACKEND_KO[b]} · {MODEL_KO[m]}",
                               (lambda b, m: lambda i, _: set_escalation_defaults(b, m))(b, m),
                               checked=is_preset(b, m), radio=True) for b, m in presets]
    items.append(pystray.Menu.SEPARATOR)
    items += [pystray.MenuItem(f"권한: {PERMISSION_KO[p]}",
                               (lambda p: lambda i, _: set_escalation_defaults(permission=p))(p),
                               checked=is_perm(p), radio=True, enabled=lambda _i: escalation_defaults() is not None)
              for p in ("plan", "ask", "auto")]
    return pystray.Menu(*items)


def single_instance() -> bool:
    """Own the app mutex. A restart (HERMES_VOICE_RESTART=1) waits up to 15 s for the old instance to exit."""
    return pc.single_instance(os.environ.pop("HERMES_VOICE_RESTART", "") == "1")


def run_headless(app: "HermesVoice") -> None:
    """No desktop (SSH, server, container): conversation lines and states go to the terminal; Enter = F8."""
    def stdin_loop() -> None:
        if not sys.stdin or not sys.stdin.isatty():
            return
        print("[Hermes Voice] Enter = 말하기 시작 / 끊기 (F8), Ctrl+C = 종료", flush=True)
        for _line in sys.stdin:
            app.on_hotkey()
    threading.Thread(target=stdin_loop, daemon=True, name="stdin-hotkey").start()
    last_state = None
    try:
        while True:
            try:
                kind, a, b = app.ui_q.get(timeout=0.5)
            except queue.Empty:
                continue
            if kind == "state" and (a, b) != last_state:
                last_state = (a, b)
                print(f"[{STATE_LABEL.get(a, a)}] {b or ''}".rstrip(), flush=True)
            elif kind in ("line", "edit_line"):
                print(f"{a}{' (정리)' if kind == 'edit_line' else ''}: {b}", flush=True)
            elif kind == "input":
                print(f"  · {a}", flush=True)
    except KeyboardInterrupt:
        pass


def start_hotkey(app: "HermesVoice"):
    """Global F8 (pynput). On Linux it needs X11; under Wayland bind `hermes_voice.py --toggle` to a key instead."""
    if pc.hotkey_needs_compositor():
        # Wayland (Omarchy/Hyprland): pynput would only see keys while our own window has focus. The compositor
        # runs `hermes_voice.py --toggle` instead (install_omarchy.sh adds the F8 binding).
        log.info("Wayland: hotkey comes from the compositor binding (`hermes_voice.py --toggle`)")
        return None
    if keyboard is None:
        log.warning("global hotkey unavailable (pynput needs X11); use `hermes_voice.py --toggle`")
        return None
    # GlobalHotKeys never fires for a lone function key, so match the key in a plain listener.
    target = getattr(keyboard.Key, CONFIG["hotkey"].lower())
    held = [False]

    def on_press(key):
        if key == target and not held[0]:          # first press only; auto-repeat ignored
            held[0] = True
            app.on_hotkey()

    def on_release(key):
        if key == target:
            held[0] = False

    try:
        hotkey = keyboard.Listener(on_press=on_press, on_release=on_release)
        hotkey.start()
        return hotkey
    except Exception:
        log.exception("global hotkey failed; use `hermes_voice.py --toggle`")
        return None


def main() -> None:
    args = sys.argv[1:]
    if "--toggle" in args or "--stop" in args:      # Linux: talk to the running instance (desktop shortcut)
        word = "toggle" if "--toggle" in args else "quit"
        if not pc.send_command(word):
            print("Hermes Voice is not running.", file=sys.stderr)
            sys.exit(1)
        return
    headless = "--headless" in args or not pc.has_display() or pystray is None
    if not single_instance():
        print("Hermes Voice is already running (use --toggle to start/stop talking).", file=sys.stderr)
        return
    # pythonw has no console: a native crash (onnx / WebRTC) would vanish without a trace (01:03 the app just
    # disappeared). faulthandler writes the stack of every thread to logs/crash.log instead.
    import faulthandler
    global _crash_log
    _crash_log = open(APP_DIR / "logs" / "crash.log", "a", encoding="utf-8")
    _crash_log.write(f"--- started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    _crash_log.flush()
    faulthandler.enable(_crash_log, all_threads=True)
    threading.excepthook = lambda a: log.error("thread %s crashed", a.thread.name if a.thread else "?",
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    app = HermesVoice()
    pc.serve_commands({"toggle": app.on_hotkey, "quit": lambda: os._exit(0)})
    if not pc.IS_WIN:
        threading.Thread(target=pc.warm_asr, args=(CONFIG,), daemon=True).start()
    if headless:
        log.info("no desktop session: running headless")
        hotkey = start_hotkey(app) if pc.has_display() else None
        threading.Thread(target=app.audio_loop, daemon=True).start()
        threading.Thread(target=warm_prompts, daemon=True).start()
        app.set_state(IDLE)
        log.info("Hermes Voice started (headless)")
        run_headless(app)
        if hotkey:
            hotkey.stop()
        os._exit(0)
    bubble = Bubble(app)

    def quit_app(icon, _item):
        log.info("quit from the tray menu")
        icon.stop()
        bubble.root.after(0, bubble.root.destroy)

    def toggle_bubble(_icon, _item):
        bubble.enabled = not bubble.enabled
        if not bubble.enabled:
            bubble.root.after(0, lambda: bubble.show(False))

    corners = [("오른쪽 가운데", "right-center"), ("오른쪽 아래", "bottom-right"), ("왼쪽 아래", "bottom-left"), ("오른쪽 위", "top-right"),
               ("왼쪽 위", "top-left"), ("왼쪽 가운데", "left-center")]
    position_menu = pystray.Menu(
        *[pystray.MenuItem(label, (lambda c: lambda _i, _it: bubble.set_corner(c))(c),
                           checked=(lambda c: lambda _i: CONFIG.get("bubble_corner") == c)(c), radio=True)
          for label, c in corners],
        pystray.MenuItem("직접 옮긴 위치 (말풍선을 끌어서 옮기세요)", None,
                         checked=lambda _i: CONFIG.get("bubble_corner") == "custom", enabled=False))

    icon = pystray.Icon("hermes-voice", tray_image(STATE_COLOR[IDLE]), "Hermes Voice",
                        menu=pystray.Menu(
                            pystray.MenuItem("말하기 시작 / 끊기 (F8)", lambda i, _: app.on_hotkey(),
                                             default=True),
                            pystray.MenuItem("말풍선 표시", toggle_bubble,
                                             checked=lambda _i: bubble.enabled),
                            pystray.MenuItem("말풍선 위치", position_menu),
                            pystray.MenuItem(lambda _i: f"목소리 볼륨: {round(CONFIG['tts_volume'] * 100)}%",
                                             None, enabled=False),
                            pystray.MenuItem("목소리 크게 (+10%)", lambda i, _: save_settings(
                                tts_volume=round(min(VOL_MAX, CONFIG["tts_volume"] + 0.1), 2))),
                            pystray.MenuItem("목소리 작게 (−10%)", lambda i, _: save_settings(
                                tts_volume=round(max(VOL_MIN, CONFIG["tts_volume"] - 0.1), 2))),
                            pystray.MenuItem("설정…", lambda i, _: subprocess.Popen(
                                [str(pc.venv_python(gui=True)),
                                 str(APP_DIR / "settings_panel.py")], cwd=str(APP_DIR))),
                            pystray.MenuItem("에러 해결 기본값", escalation_menu()),
                            pystray.MenuItem("로컬 모델 Strata", pystray.Menu(
                                pystray.MenuItem("켜기", lambda i, _: threading.Thread(
                                    target=strata_control, args=("on",), daemon=True).start()),
                                pystray.MenuItem("끄기", lambda i, _: threading.Thread(
                                    target=strata_control, args=("off",), daemon=True).start()),
                                pystray.MenuItem("자동으로 켜고 끄기 (게임 감지)", lambda i, _: threading.Thread(
                                    target=strata_control, args=("auto",), daemon=True).start()))),
                            pystray.MenuItem("로그 열기", lambda i, _: pc.open_path(
                                APP_DIR / "logs" / "hermes-voice.log")),
                            pystray.MenuItem("앱 다시 시작", lambda i, _: (i.stop(), restart_app())),
                            pystray.MenuItem("종료", quit_app)))
    bubble.icon = icon
    icon.run_detached()

    hotkey = start_hotkey(app)
    threading.Thread(target=app.audio_loop, daemon=True).start()
    # warm the TTS model and pre-render the fixed prompts so greetings play instantly
    threading.Thread(target=warm_prompts, daemon=True).start()
    app.set_state(IDLE)
    log.info("Hermes Voice started")
    bubble.root.mainloop()
    if hotkey:
        hotkey.stop()
    os._exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("fatal")
        raise
