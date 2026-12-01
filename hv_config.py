"""Shared imports, paths, settings (DEFAULTS / config.json -> CONFIG) and the log.
(split out of hermes_voice.py on 2026-11-22; hermes_voice re-exports every name, so hermes_voice.X still works)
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
    "local_autostart": True,        # start Bonsai / the 9B when a request needs it...
    "local_idle_min": 20,           # ...and stop it after this many minutes unused (0 = never)
    "web_to_cloud": True,           # a local voice model hands news / web search to the first cloud model
    "tool_loop_same": 6,            # the same tool call this many times in a row = a loop: stop the turn
    "tool_loop_max": 40,            # ...or this many tool calls in one voice turn
    "local_model_rule": ("[음성 답변 언어 규칙: 반드시 자연스러운 한국어로만 답해라. 영어 단어, 한자, 일본어, 아랍어 같은 다른 글자를 "
                         "섞지 마라. 외래어와 제품 이름은 한글로 소리 나는 대로 써라(예: 우분투, 윈도우, 리눅스 민트). "
                         "자주 나오는 이름의 바른 표기: 앤트로픽, 클로드, 페이블, 미토스, 하이쿠, 소네트, 오퍼스, 오픈에이아이, "
                         "구글 딥마인드.]"),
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
