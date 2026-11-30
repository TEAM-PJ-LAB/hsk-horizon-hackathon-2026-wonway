"""Conversational control of the FX agent, in Korean and English.

Messages are mapped to a small, closed set of intents by a deterministic parser, so nothing
a user (or a model) types can do more than read state or change the agent-side settings below.
On-chain limits stay with the desk owner: chat can tighten the agent's behaviour, never loosen
what the contract enforces. An optional `llm` callable can translate free-form text into one of
the same intents; its output goes through the same validation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .agent import FxAgent

RISK_PROFILES: dict[str, dict[str, Any]] = {
    "conservative": dict(min_edge_bps=15.0, arb_fraction=0.5, max_pool_share_bps=100, max_rebalance_cost_bps=45),
    "balanced": dict(min_edge_bps=5.0, arb_fraction=1.0, max_pool_share_bps=200, max_rebalance_cost_bps=60),
    "aggressive": dict(min_edge_bps=2.0, arb_fraction=1.0, max_pool_share_bps=400, max_rebalance_cost_bps=80),
}

_NUMBER = r"(\d[\d,]*(?:\.\d+)?)"


@dataclass
class ChatResult:
    intent: str
    reply: str
    changes: dict[str, Any] = field(default_factory=dict)
    ok: bool = True


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _is_korean(message: str) -> bool:
    return any("가" <= ch <= "힣" for ch in message)


# (intent, pattern). Order matters: the first match wins.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("why", re.compile(r"(왜|이유|\bwhy\b|explain)", re.I)),
    ("pause", re.compile(r"(멈춰|멈추|정지|중단|\bpause\b|\bstop\b|\bhalt\b)", re.I)),
    ("resume", re.compile(r"(재개|다시\s*시작|\bresume\b|\bunpause\b)", re.I)),
    ("risk_profile", re.compile(r"(보수적|안전하게|conservative|공격적|aggressive|균형|중립|balanced)", re.I)),
    ("trade_size", re.compile(rf"(?:거래\s*크기|1회\s*한도|포지션\s*크기|trade size|position size|per[- ]trade(?: cap)?)\D{{0,12}}{_NUMBER}", re.I)),
    ("frequency", re.compile(rf"(?:{_NUMBER}\s*(?:초|s\b|sec|seconds?)\s*(?:마다|간격)?|every\s+{_NUMBER}\s*(?:s\b|sec|seconds?))", re.I)),
    ("min_edge", re.compile(rf"(?:최소\s*(?:수익|엣지|마진)|min(?:imum)?\s*edge)\D{{0,12}}{_NUMBER}", re.I)),
    ("desk_spread", re.compile(rf"(?:데스크\s*스프레드|수수료|desk spread|spread)\D{{0,12}}{_NUMBER}", re.I)),
    ("krw_share", re.compile(rf"(?:원화\s*비중|krw share|target krw)\D{{0,12}}{_NUMBER}", re.I)),
    ("status", re.compile(r"(상태|현황|포지션|손익|잔고|status|position|pnl|p&l|balance)", re.I)),
    ("help", re.compile(r"(도움|명령|help|commands?)", re.I)),
]


class ChatController:
    def __init__(self, agent: FxAgent, clock: Callable[[], float], llm: Callable[[str], dict[str, Any]] | None = None) -> None:
        self.agent = agent
        self.clock = clock
        self.llm = llm
        self.paused_by_chat = False

    # ------------------------------------------------------------------ entry point

    def handle(self, message: str) -> ChatResult:
        korean = _is_korean(message)
        intent, value = self._parse(message)
        if intent is None and self.llm is not None:
            try:
                guess = self.llm(message)
                intent, value = guess.get("intent"), guess.get("value")
            except Exception:  # a model failure must never break the control channel
                intent = None
        handler = getattr(self, f"_do_{intent}", None) if intent else None
        if handler is None:
            return ChatResult("unknown", self._say(korean, "이해하지 못했습니다. '도움'이라고 입력해 보세요.",
                                                   "I did not understand that. Try 'help'."), ok=False)
        result: ChatResult = handler(value, korean)
        self.agent.journal.record(self.clock(), "chat", message=message, intent=result.intent, changes=result.changes)
        return result

    def _parse(self, message: str) -> tuple[str | None, Any]:
        for intent, pattern in _PATTERNS:
            match = pattern.search(message)
            if not match:
                continue
            if intent == "risk_profile":
                word = match.group(1).lower()
                profile = ("conservative" if word in ("보수적", "안전하게", "conservative")
                           else "aggressive" if word in ("공격적", "aggressive") else "balanced")
                return intent, profile
            groups = [g for g in match.groups() if g and re.fullmatch(_NUMBER, g)]
            return intent, (_num(groups[0]) if groups else None)
        return None, None

    @staticmethod
    def _say(korean: bool, ko: str, en: str) -> str:
        return ko if korean else en

    # ------------------------------------------------------------------ intents

    def _do_status(self, _value: Any, korean: bool) -> ChatResult:
        s = self.agent.snapshot(self.clock())
        ko = (f"기준 환율 {s['ref_rate']:,.2f}원, 풀 {s['pool_rate']:,.2f}원(괴리 {s['deviation_bps']} bp). "
              f"재고 {s['usd_balance']:,.0f} USD / {s['krw_balance']:,.0f} KRW (원화 비중 {s['krw_share_bps'] / 100:.1f}%). "
              f"NAV {s['nav_usd']:,.2f} USD. 차익 {s['realized_profit_usd']:,.2f}, 데스크 스프레드 {s['spread_income_usd']:,.2f}, "
              f"재조정 비용 {s['rebalance_cost_usd']:,.2f} USD. 오늘 남은 한도 {s['remaining_daily_usd']:,.0f} USD. "
              f"{'정지 상태' if s['paused'] or self.paused_by_chat else '가동 중'}.")
        en = (f"Reference {s['ref_rate']:,.2f} KRW/USD, pool {s['pool_rate']:,.2f} (gap {s['deviation_bps']} bps). "
              f"Inventory {s['usd_balance']:,.0f} USD / {s['krw_balance']:,.0f} KRW (KRW share {s['krw_share_bps'] / 100:.1f}%). "
              f"NAV {s['nav_usd']:,.2f} USD. Spread capture {s['realized_profit_usd']:,.2f}, desk spread {s['spread_income_usd']:,.2f}, "
              f"rebalance cost {s['rebalance_cost_usd']:,.2f} USD. Daily allowance left {s['remaining_daily_usd']:,.0f} USD. "
              f"{'Paused' if s['paused'] or self.paused_by_chat else 'Running'}.")
        return ChatResult("status", self._say(korean, ko, en))

    def _do_why(self, _value: Any, korean: bool) -> ChatResult:
        decisions = self.agent.journal.of_kind("trade", "refuse", "rebalance", "idle", "halted", "fill")
        if not decisions:
            return ChatResult("why", self._say(korean, "아직 내린 결정이 없습니다.", "No decisions yet."))
        last = decisions[-1]
        reason = last.get("reason") or last.get("route", "")
        return ChatResult("why", self._say(korean, f"마지막 결정: {last['kind']} ({reason})",
                                           f"Last decision: {last['kind']} ({reason})"))

    def _do_pause(self, _value: Any, korean: bool) -> ChatResult:
        self.paused_by_chat = True
        return ChatResult("pause", self._say(korean, "에이전트를 멈췄습니다. '재개'로 다시 시작합니다.",
                                             "Agent paused. Say 'resume' to continue."), {"paused": True})

    def _do_resume(self, _value: Any, korean: bool) -> ChatResult:
        self.paused_by_chat = False
        if self.agent.desk.paused():
            return ChatResult("resume", self._say(
                korean, "대화로 건 정지는 풀었지만, 데스크 컨트랙트가 정지 상태입니다. 소유자만 재개할 수 있습니다.",
                "Chat pause lifted, but the desk contract is paused. Only the owner can unpause it."), {"paused": True})
        return ChatResult("resume", self._say(korean, "에이전트를 재개했습니다.", "Agent resumed."), {"paused": False})

    def _do_risk_profile(self, profile: Any, korean: bool) -> ChatResult:
        if profile not in RISK_PROFILES:
            return self._invalid(korean)
        changes = RISK_PROFILES[profile]
        for key, value in changes.items():
            setattr(self.agent.config, key, value)
        names = {"conservative": "보수적", "balanced": "균형", "aggressive": "공격적"}
        return ChatResult("risk_profile", self._say(
            korean, f"위험 성향을 '{names[profile]}'으로 바꿨습니다. 최소 수익 {changes['min_edge_bps']} bp, 풀 점유 한도 {changes['max_pool_share_bps'] / 100:.0f}%.",
            f"Risk profile set to {profile}: minimum edge {changes['min_edge_bps']} bps, pool share cap {changes['max_pool_share_bps'] / 100:.0f}%."),
            {"risk_profile": profile, **changes})

    def _do_trade_size(self, value: Any, korean: bool) -> ChatResult:
        if not value or value <= 0:
            return self._invalid(korean)
        tokens = self.agent.desk.tokens
        on_chain = self.agent.desk.limits().per_trade_cap_usd
        requested = int(value * tokens.usd_unit)
        applied = min(requested, on_chain)
        self.agent.config.soft_per_trade_cap_usd = applied
        shown = applied / tokens.usd_unit
        note_ko = " (온체인 한도보다 크게는 설정할 수 없어 그 값으로 맞췄습니다)" if requested > on_chain else ""
        note_en = " (capped at the on-chain limit)" if requested > on_chain else ""
        return ChatResult("trade_size", self._say(korean, f"1회 거래 크기를 {shown:,.0f} USD로 설정했습니다{note_ko}.",
                                                  f"Trade size set to {shown:,.0f} USD{note_en}."),
                          {"soft_per_trade_cap_usd": shown})

    def _do_frequency(self, value: Any, korean: bool) -> ChatResult:
        if not value or not 1 <= value <= 3_600:
            return self._invalid(korean)
        self.agent.config.tick_interval_s = float(value)
        return ChatResult("frequency", self._say(korean, f"{value:g}초마다 시장을 확인합니다.",
                                                 f"Checking the market every {value:g} seconds."),
                          {"tick_interval_s": float(value)})

    def _do_min_edge(self, value: Any, korean: bool) -> ChatResult:
        if value is None or not 0 <= value <= 500:
            return self._invalid(korean)
        self.agent.config.min_edge_bps = float(value)
        return ChatResult("min_edge", self._say(korean, f"최소 기대 수익을 {value:g} bp로 설정했습니다.",
                                                f"Minimum edge set to {value:g} bps."), {"min_edge_bps": float(value)})

    def _do_desk_spread(self, value: Any, korean: bool) -> ChatResult:
        guard = self.agent.desk.limits().max_deviation_bps
        if value is None or not 0 <= value <= guard:
            return ChatResult("desk_spread", self._say(
                korean, f"데스크 스프레드는 0~{guard} bp 사이여야 합니다(온체인 괴리 한도).",
                f"Desk spread must be between 0 and {guard} bps (the on-chain deviation guard)."), ok=False)
        self.agent.config.desk_spread_bps = int(value)
        return ChatResult("desk_spread", self._say(korean, f"데스크 스프레드를 {int(value)} bp로 설정했습니다.",
                                                   f"Desk spread set to {int(value)} bps."), {"desk_spread_bps": int(value)})

    def _do_krw_share(self, value: Any, korean: bool) -> ChatResult:
        if value is None or not 10 <= value <= 90:
            return self._invalid(korean)
        self.agent.config.target_krw_share_bps = int(value * 100)
        return ChatResult("krw_share", self._say(korean, f"목표 원화 비중을 {value:g}%로 설정했습니다.",
                                                 f"Target KRW share set to {value:g}%."),
                          {"target_krw_share_bps": int(value * 100)})

    def _do_help(self, _value: Any, korean: bool) -> ChatResult:
        ko = ("할 수 있는 말: 상태 / 왜 / 멈춰 / 재개 / 보수적으로·균형·공격적으로 / 거래 크기 3000달러 / "
              "30초마다 / 최소 수익 10bp / 데스크 스프레드 15bp / 원화 비중 60%")
        en = ("Try: status / why / pause / resume / conservative·balanced·aggressive / trade size 3000 / "
              "every 30s / min edge 10 bps / desk spread 15 bps / krw share 60%")
        return ChatResult("help", self._say(korean, ko, en))

    def _invalid(self, korean: bool) -> ChatResult:
        return ChatResult("invalid", self._say(korean, "값이 허용 범위를 벗어났습니다.", "That value is out of range."), ok=False)
