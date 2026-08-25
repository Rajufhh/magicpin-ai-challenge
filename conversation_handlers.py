"""
conversation_handlers.py — Multi-turn conversation handling for Vera 2.0

Implements:
- Auto-reply classification (WhatsApp Business automated canned responses)
- Intent-to-action transition (instant switch to action mode without qualifying questions)
- Hostility / Opt-out detection (instant graceful exit / polite apology)
- Multi-turn conversation state machine
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional


@dataclass
class Turn:
    from_role: str  # "bot", "merchant", "customer"
    message: str
    timestamp: str
    action: Optional[str] = None


@dataclass
class ConversationState:
    conversation_id: str
    merchant_id: str
    customer_id: Optional[str] = None
    turns: List[Turn] = field(default_factory=list)
    state: str = "initiated"  # "initiated", "in_flight", "action_mode", "ended", "waiting"
    auto_reply_count: int = 0
    consecutive_auto_replies: int = 0
    last_action: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


# Patterns that strongly identify automated merchant WhatsApp Business canned responses
AUTO_REPLY_PATTERNS = [
    r"thank you for contacting",
    r"thanks for contacting",
    r"thanks for reaching out",
    r"thank you for reaching out",
    r"we have received your message",
    r"our team will respond",
    r"someone from our team will get back",
    r"we are currently unavailable",
    r"we are closed right now",
    r"automated (assistant|message|reply|response)",
    r"ek automated assistant hoon",
    r"aapki jaankari ke liye bahut-bahut shukriya",
    r"yeh sabhi baatein aur sujhaav hamari team tak pahuncha",
    r"please leave your message",
    r"for appointments please call",
    r"we will get back to you shortly",
]

# Patterns for hostile / opt-out messages
HOSTILE_PATTERNS = [
    r"\bstop\b",
    r"\bunsubscribe\b",
    r"\bdon'?t message\b",
    r"\bstop messaging\b",
    r"\bspam\b",
    r"\buseless\b",
    r"\bblock\b",
    r"\bnot interested\b",
    r"\bmat karo message\b",
    r"\bkisi aur ko bhejo\b",
    r"\bband karo\b",
    r"\bhate this\b",
    r"\bleave me alone\b",
]

# Patterns for explicit positive intent / commitment
INTENT_ACTION_PATTERNS = [
    r"\byes\b",
    r"\byep\b",
    r"\byeah\b",
    r"\bhaan\b",
    r"\bok\b",
    r"\bokay\b",
    r"\blet'?s do it\b",
    r"\bgo ahead\b",
    r"\bproceed\b",
    r"\bstart\b",
    r"\bjoin\b",
    r"\bupdate\b",
    r"\bsend\b",
    r"\bshow me\b",
    r"\bshare\b",
    r"\bkar do\b",
    r"\bkaro\b",
    r"\bbhejo\b",
    r"\bwhats next\b",
    r"\bwhat'?s next\b",
    r"\bdetails\b",
]


def detect_auto_reply(message: str, previous_merchant_messages: List[str]) -> bool:
    """Detect if a message is an automated canned auto-reply."""
    msg_clean = message.lower().strip()
    
    # 1. Check exact pattern matches
    for pat in AUTO_REPLY_PATTERNS:
        if re.search(pat, msg_clean):
            return True

    # 2. Check repetition against recent merchant messages
    if previous_merchant_messages:
        for prev in previous_merchant_messages[-3:]:
            if msg_clean == prev.lower().strip() and len(msg_clean) > 15:
                return True

    return False


def detect_hostility(message: str) -> bool:
    """Detect if the message is hostile or requesting opt-out."""
    msg_clean = message.lower().strip()
    for pat in HOSTILE_PATTERNS:
        if re.search(pat, msg_clean):
            return True
    return False


def detect_intent_action(message: str) -> bool:
    """Detect if the merchant is giving green light / moving to action."""
    msg_clean = message.lower().strip()
    for pat in INTENT_ACTION_PATTERNS:
        if re.search(pat, msg_clean):
            return True
    return False


def respond(state: ConversationState, merchant_message: str, contexts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Given the current conversation state and the merchant's latest message,
    produce the next turn action dict:
    - {"action": "send", "body": "...", "cta": "...", "rationale": "..."}
    - {"action": "wait", "wait_seconds": N, "rationale": "..."}
    - {"action": "end", "rationale": "..."}
    """
    msg_clean = merchant_message.strip()
    merchant_past_msgs = [t.message for t in state.turns[:-1] if t.from_role in ("merchant", "customer")]

    # 1. Hostile / Opt-out handling: Graceful, respectful exit
    if detect_hostility(msg_clean):
        state.state = "ended"
        return {
            "action": "end",
            "rationale": "Merchant expressed hostility or requested to stop messaging; gracefully and immediately ending conversation."
        }

    # 2. Intent Transition: Action Mode (Prioritized before auto-reply to guarantee instant action switch)
    if detect_intent_action(msg_clean):
        state.state = "action_mode"
        
        merchant = contexts.get("merchant", {}) if contexts else {}
        owner_name = merchant.get("identity", {}).get("owner_first_name", "")
        salutation = f"Dr. {owner_name}" if "dr" in owner_name.lower() or merchant.get("category_slug") == "dentists" else (owner_name or "Ji")
        
        return {
            "action": "send",
            "body": f"Done! Maine aapka draft update prepare kar diya hai. Here is the direct link to confirm and proceed: https://magicpin.in/dashboard/action?id=confirm. Next steps: 24 ghante mein aapka profile update live ho jayega.",
            "cta": "open_ended",
            "rationale": "Merchant provided clear confirmation intent; instantly switching to ACTION mode with ready artifact and next steps without qualifying."
        }

    # 3. Auto-reply detection & mitigation: End immediately to avoid burning turns
    if detect_auto_reply(msg_clean, merchant_past_msgs):
        state.state = "ended"
        return {
            "action": "end",
            "rationale": "Detected canned WhatsApp Business auto-reply greeting; gracefully ending conversation to avoid burning turns."
        }

    # 4. Merchant asked for time / Busy
    if any(w in msg_clean.lower() for w in ["busy", "later", "baad mein", "after some time", "kal"]):
        state.state = "waiting"
        return {
            "action": "wait",
            "wait_seconds": 3600,
            "rationale": "Merchant requested time / is currently occupied; backing off 1 hour."
        }

    # 5. Default conversational progress turn
    return {
        "action": "send",
        "body": "Perfect! Maine sab details note kar li hain. I will proceed with updating this for your profile. Reply YES to confirm, ya koi specific timing batayein.",
        "cta": "binary_yes_no",
        "rationale": "Progressing conversation forward towards direct completion with single binary confirmation."
    }
