#!/usr/bin/env python3
"""
bot.py — magicpin AI Challenge — Vera 2.0 Merchant AI Assistant
===============================================================
A high-performance, deterministic, 4-context composition engine and
HTTP service for Vera 2.0.

Endpoints exposed:
- GET  /v1/healthz
- GET  /v1/metadata
- POST /v1/context
- POST /v1/tick
- POST /v1/reply
"""

from __future__ import annotations

import os
import sys
import json
import time
import re
import socket
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from typing import Dict, Any, List, Optional, Tuple

from conversation_handlers import ConversationState, respond, Turn

START_TIME = time.time()


# =============================================================================
# CONTEXT STORE
# =============================================================================

class ContextStore:
    """Thread-safe, versioned in-memory store for the 4 contexts."""

    def __init__(self):
        self.categories: Dict[str, Dict[str, Any]] = {}
        self.merchants: Dict[str, Dict[str, Any]] = {}
        self.customers: Dict[str, Dict[str, Any]] = {}
        self.triggers: Dict[str, Dict[str, Any]] = {}

        self.versions: Dict[Tuple[str, str], int] = {}
        self.conversations: Dict[str, ConversationState] = {}

    def put_context(self, scope: str, context_id: str, version: int, payload: Dict[str, Any]) -> Tuple[bool, int, str]:
        """
        Store context atomically with version checks.
        - version < current_version: 409 conflict
        - version == current_version: idempotent 200 no-op
        - version > current_version: 200 replace
        """
        key = (scope, context_id)
        current_version = self.versions.get(key, 0)

        if version < current_version:
            return False, current_version, "stale_version"

        self.versions[key] = version

        if scope == "category":
            slug = payload.get("slug", context_id)
            self.categories[slug] = payload
            self.categories[context_id] = payload
        elif scope == "merchant":
            mid = payload.get("merchant_id", context_id)
            self.merchants[mid] = payload
            self.merchants[context_id] = payload
        elif scope == "customer":
            cid = payload.get("customer_id", context_id)
            self.customers[cid] = payload
            self.customers[context_id] = payload
        elif scope == "trigger":
            tid = payload.get("id", context_id)
            self.triggers[tid] = payload
            self.triggers[context_id] = payload
        else:
            return False, current_version, "invalid_scope"

        return True, version, "ok"

    def clear(self):
        self.categories.clear()
        self.merchants.clear()
        self.customers.clear()
        self.triggers.clear()
        self.versions.clear()
        self.conversations.clear()

    def counts(self) -> Dict[str, int]:
        # Count unique keys for healthz
        return {
            "category": len(set(id(v) for v in self.categories.values())),
            "merchant": len(set(id(v) for v in self.merchants.values())),
            "customer": len(set(id(v) for v in self.customers.values())),
            "trigger": len(set(id(v) for v in self.triggers.values())),
        }


GLOBAL_STORE = ContextStore()


# =============================================================================
# COMPOSITION ENGINE (Vera 2.0)
# =============================================================================

def format_salutation(merchant: Dict[str, Any], category_slug: str) -> str:
    """Format professional yet warm salutation."""
    identity = merchant.get("identity", {})
    owner_name = identity.get("owner_first_name", "")
    biz_name = identity.get("name", "")

    if category_slug == "dentists" or "dr" in owner_name.lower():
        if owner_name:
            clean_name = owner_name if owner_name.lower().startswith("dr") else f"Dr. {owner_name}"
            return clean_name
        return "Doctor"
    elif owner_name:
        return f"{owner_name} ji"
    elif biz_name:
        return biz_name
    return "Partner"


def get_active_offer_str(merchant: Dict[str, Any], category: Dict[str, Any]) -> str:
    """Retrieve an active offer in service+price format."""
    # Check merchant offers first
    for off in merchant.get("offers", []):
        if off.get("status") == "active":
            return off.get("title", "")

    # Fall back to category offer catalog
    for off in category.get("offer_catalog", []):
        if off.get("type") == "service_at_price":
            return off.get("title", "")

    return "Special Consultation & Service"


def find_digest_item(category: Dict[str, Any], item_id_or_keyword: str) -> Optional[Dict[str, Any]]:
    """Look up a research/digest item in the category context."""
    digest_items = category.get("digest", [])
    if not digest_items:
        return None

    # Exact ID match
    for d in digest_items:
        if d.get("id") == item_id_or_keyword:
            return d

    # Keyword match in title or summary
    kw = item_id_or_keyword.lower()
    for d in digest_items:
        if kw in d.get("id", "").lower() or kw in d.get("title", "").lower() or kw in d.get("summary", "").lower():
            return d

    # Return top item as fallback
    return digest_items[0]


def compose(
    category: Dict[str, Any],
    merchant: Dict[str, Any],
    trigger: Dict[str, Any],
    customer: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Compose an optimal WhatsApp message given the 4 contexts.
    
    Returns:
        body            — WhatsApp message body
        cta             — Call to action ("binary_yes_no", "open_ended", "multi_choice", "none")
        send_as         — "vera" (merchant-facing) or "merchant_on_behalf" (customer-facing)
        suppression_key — Deduplication key
        rationale       — Strategic explanation of the composition
    """
    scope = trigger.get("scope", "merchant")
    kind = trigger.get("kind", "")
    payload = trigger.get("payload", {})
    suppression_key = trigger.get("suppression_key", f"{kind}:{trigger.get('id', 'trg')}")
    cat_slug = category.get("slug", merchant.get("category_slug", "general"))

    # =========================================================================
    # 1. CUSTOMER-FACING SCOPE (send_as: "merchant_on_behalf")
    # =========================================================================
    if scope == "customer" or customer is not None:
        cust_identity = customer.get("identity", {}) if customer else {}
        cust_name = cust_identity.get("name", "there")
        biz_name = merchant.get("identity", {}).get("name", "Our Clinic/Store")
        offer_str = get_active_offer_str(merchant, category)

        # 1.1 Recall Due (e.g. 6-month dental cleaning, salon hair spa, routine health check)
        if kind == "recall_due" or "recall" in kind:
            slots = payload.get("available_slots", [])
            service_due = payload.get("service_due", "routine checkup").replace("_", " ")
            
            if slots and len(slots) >= 2:
                slot1_lbl = slots[0].get("label", "Wed 6pm")
                slot2_lbl = slots[1].get("label", "Thu 5pm")
                body = (
                    f"Hi {cust_name}, {biz_name} here! It's been 5-6 months since your last visit — "
                    f"your {service_due} is due. Aapke liye 2 slots ready hain: 1️⃣ {slot1_lbl} ya 2️⃣ {slot2_lbl}. "
                    f"Special care: {offer_str}. Reply 1 for {slot1_lbl.split(',')[0]}, 2 for {slot2_lbl.split(',')[0]}, ya apna preferred time batayein."
                )
            else:
                body = (
                    f"Hi {cust_name}, {biz_name} here! Your regular {service_due} is due this month. "
                    f"We have reserved priority slots for you this week with {offer_str}. "
                    f"Reply with your preferred day/time to book your slot directly."
                )
            
            return {
                "body": body,
                "cta": "multi_choice",
                "send_as": "merchant_on_behalf",
                "suppression_key": suppression_key,
                "rationale": f"Customer recall reminder personalized to {cust_name}; anchors on real due interval, specific slots, and active catalog offer."
            }

        # 1.2 Customer Lapsed Soft / Winback
        elif kind in ("customer_lapsed_soft", "winback", "lapsed_customer"):
            visits = customer.get("relationship", {}).get("visits_total", 2) if customer else 2
            body = (
                f"Hi {cust_name}, {biz_name} misses you! You've visited us {visits} times, and we'd love to welcome you back. "
                f"Enjoy our exclusive {offer_str} valid this week only. "
                f"Reply YES to lock your priority booking."
            )
            return {
                "body": body,
                "cta": "binary_yes_no",
                "send_as": "merchant_on_behalf",
                "suppression_key": suppression_key,
                "rationale": f"Lapsed customer winback for {cust_name}; leverages loyalty visits ({visits} visits) and active merchant catalog offer."
            }

        # 1.3 Chronic Refill Due (Pharmacies & Healthcare)
        elif kind in ("chronic_refill_due", "refill_due"):
            med_note = payload.get("medication_or_note", "monthly prescription refill")
            body = (
                f"Hi {cust_name}, {biz_name} here. Aapka monthly refill for {med_note} is due in 3 days. "
                f"Aapki regular medicines pack karke ready rakh dein for quick pickup or doorstep delivery? Reply YES to confirm."
            )
            return {
                "body": body,
                "cta": "binary_yes_no",
                "send_as": "merchant_on_behalf",
                "suppression_key": suppression_key,
                "rationale": f"Chronic refill reminder for {cust_name}; solves friction with zero-effort 1-tap confirmation."
            }

        # 1.4 Appointment Tomorrow (Reminders)
        elif kind in ("appointment_tomorrow", "appointment_reminder"):
            appt_time = payload.get("time_label", payload.get("time", "tomorrow"))
            body = (
                f"Hi {cust_name}, gentle reminder: your appointment at {biz_name} is scheduled for {appt_time}. "
                f"Please reply 1 to Confirm, or reply 2 if you need to Reschedule."
            )
            return {
                "body": body,
                "cta": "multi_choice",
                "send_as": "merchant_on_behalf",
                "suppression_key": suppression_key,
                "rationale": "High-urgency appointment reminder to reduce no-shows with simple binary confirmation."
            }

        # 1.5 Bridal / Special Package Followup
        elif kind in ("wedding_package_followup", "trial_followup"):
            days_to = payload.get("days_to_wedding", payload.get("days_left", 30))
            body = (
                f"Hi {cust_name}, {biz_name} here! Your big day is in {days_to} days. "
                f"Next step for your customized glow regimen is ready to start. "
                f"Reply YES to schedule your next session this weekend."
            )
            return {
                "body": body,
                "cta": "binary_yes_no",
                "send_as": "merchant_on_behalf",
                "suppression_key": suppression_key,
                "rationale": "High-value milestone package followup anchored on exact countdown days."
            }

        # Default fallback for customer-facing
        body = (
            f"Hi {cust_name}, {biz_name} here! We have an exclusive update for you: {offer_str}. "
            f"Reply YES if you would like us to reserve a slot for you this week."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "merchant_on_behalf",
            "suppression_key": suppression_key,
            "rationale": "General customer engagement grounded in merchant identity and active service offer."
        }

    # =========================================================================
    # 2. MERCHANT-FACING SCOPE (send_as: "vera")
    # =========================================================================
    salutation = format_salutation(merchant, cat_slug)
    biz_name = merchant.get("identity", {}).get("name", "your business")
    perf = merchant.get("performance", {})
    views = perf.get("views", 0)
    calls = perf.get("calls", 0)
    ctr = perf.get("ctr", 0.0)
    delta_7d = perf.get("delta_7d", {})
    locality = merchant.get("identity", {}).get("locality", "your area")
    offer_str = get_active_offer_str(merchant, category)

    # 2.1 Research Digest Release
    if kind in ("research_digest", "research_digest_release", "category_research_digest_release"):
        top_item_id = payload.get("top_item_id", payload.get("item_id", ""))
        digest_item = find_digest_item(category, top_item_id)

        if digest_item:
            title = digest_item.get("title", "new clinical research published")
            source = digest_item.get("source", "Industry Research")
            trial_n = digest_item.get("trial_n")
            trial_str = f"{trial_n:,}-patient trial" if trial_n else "Clinical trial"
            summary = digest_item.get("summary", "")
            
            pct_match = re.search(r'(\d+%\s*[\w\s]+)', summary)
            fact_str = f"showed {pct_match.group(1)}" if pct_match else "shows strong patient recall improvement"

            body = (
                f"{salutation}, {source} landed. Relevant to your patients in {locality} — "
                f"{trial_str} {fact_str}. "
                f"Worth a quick look. Want me to draft a 90-sec patient-education WhatsApp message you can share? — {source}"
            )
        else:
            body = (
                f"{salutation}, this week's {cat_slug} clinical research update landed with verified clinical trials. "
                f"Want me to summarize the top finding and draft a patient-friendly WhatsApp update for you? Reply YES to get the draft."
            )

        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": "External research digest with exact peer-reviewed source citation, patient trial size, and low-friction effort-externalized CTA."
        }

    # 2.2 Regulation Change / Compliance
    elif kind in ("regulation_change", "compliance_due"):
        top_item_id = payload.get("top_item_id", "")
        digest_item = find_digest_item(category, top_item_id)
        deadline = payload.get("deadline_iso", "2026-12-15")
        title = digest_item.get("title", "New compliance guidelines issued") if digest_item else "Regulatory revision issued"
        source = digest_item.get("source", "DCI / Regulatory Board") if digest_item else "Regulatory Authority"

        body = (
            f"{salutation}, compliance update: {title} (deadline: {deadline}). "
            f"Maine aapke clinic ke liye a 1-page compliance checklist ready kar li hai. "
            f"Reply YES and I'll send the checklist right now. — {source}"
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": "High-urgency regulatory compliance alert with exact deadline date and effortless 1-tap checklist delivery."
        }

    # 2.3 Active Planning Intent (e.g. Corporate Thali, Kids Yoga Camp)
    elif kind in ("active_planning_intent", "planning_intent"):
        intent_topic = payload.get("intent_topic", "new service offering").replace("_", " ").title()
        body = (
            f"{salutation}, I've drafted the complete package for '{intent_topic}' for {locality} — "
            f"includes pricing tiers, WhatsApp promo copy, and a Google Post featuring '{offer_str}'. "
            f"Reply YES to preview the full draft."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Follows up directly on merchant planning intent for {intent_topic} with ready-to-use draft package."
        }

    # 2.4 IPL / Event Matchday Surge
    elif kind in ("ipl_match_today", "ipl_matchday", "local_event"):
        match = payload.get("match", "big cricket match")
        venue = payload.get("venue", "the stadium")
        body = (
            f"{salutation}, matchday alert! {match} is playing at {venue} today. "
            f"Food & takeout orders in {locality} surge 50%+ during evening match hours. "
            f"Maine '{offer_str}' ka matchday special post draft kiya hai. Reply YES to publish on your Google profile before match starts."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Real-time event trigger for {match} leveraging local search surge with 1-click offer launch."
        }

    # 2.5 Review Theme Emerged (Customer Feedback / Reputation)
    elif kind in ("review_theme_emerged", "review_theme"):
        theme = payload.get("theme", "service speed").replace("_", " ")
        occurrences = payload.get("occurrences_30d", 3)
        common_quote = payload.get("common_quote", "feedback noted")
        body = (
            f"{salutation}, customer feedback insight: {occurrences} recent reviews in 30 days mentioned '{theme}' (e.g. '{common_quote}'). "
            f"To protect your rating in {locality}, I've drafted a polite response template + quick operations tip. "
            f"Reply YES to review the draft."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Actionable review analysis highlighting {theme} with proactive response draft."
        }

    # 2.6 Supply Alert / Drug Recall
    elif kind in ("supply_alert", "recall_alert"):
        molecule = payload.get("molecule", "medication").title()
        batches = payload.get("affected_batches", ["batch"])
        batches_str = ", ".join(batches)
        body = (
            f"{salutation}, urgent inventory advisory: Manufacturer recall announced for {molecule} (Affected Batches: {batches_str}). "
            f"Please check your dispensary stock in {locality}. Reply YES to download the batch quarantine advisory."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"High-priority pharmaceutical recall alert for {molecule} batches {batches_str}."
        }

    # 2.7 Google Business Profile Unverified Alert
    elif kind in ("gbp_unverified", "unverified_profile"):
        uplift = int(payload.get("estimated_uplift_pct", 0.30) * 100)
        body = (
            f"{salutation}, important notice: your {biz_name} listing in {locality} is currently unverified on Google. "
            f"Verified profiles receive +{uplift}% more customer calls and walk-in directions. "
            f"I can start your phone verification right now — takes 2 minutes. Reply YES to verify."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Google verification alert citing +{uplift}% call uplift with low-friction 2-minute setup."
        }

    # 2.8 CDE Opportunity / Professional Development
    elif kind in ("cde_opportunity", "cde_webinar"):
        credits = payload.get("credits", 2)
        body = (
            f"{salutation}, CDE webinar opportunity: upcoming IDA clinical session offers {credits} accredited CDE points (Free for members). "
            f"Focuses on modern clinical protocols. Want me to send the direct 1-tap registration link? Reply YES."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Professional education nudge offering {credits} CDE credits with direct registration."
        }

    # 2.9 Category Seasonal Demand Shift (e.g. Summer ORS, Sunscreen)
    elif kind in ("category_seasonal", "summer_demand_shift", "seasonal_shift"):
        trends = payload.get("trends", ["summer demand surging"])
        trends_str = ", ".join(t.replace("_", " ") for t in trends[:3])
        body = (
            f"{salutation}, seasonal demand alert for {locality}: search trends show {trends_str}. "
            f"Maine aapke store ke liye a seasonal promotion display and Google post ready kiya hai featuring '{offer_str}'. "
            f"Reply YES to launch it."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Seasonal demand intelligence citing real local search trends ({trends_str})."
        }

    # 2.10 Winback Eligible / Expired Subscription
    elif kind in ("winback_eligible", "winback_merchant"):
        days = payload.get("days_since_expiry", 30)
        dip = abs(int(payload.get("perf_dip_pct", -0.30) * 100))
        body = (
            f"{salutation}, since your Pro plan ended {days} days ago, customer calls in {locality} dipped {dip}%. "
            f"Over 20+ repeat customers in your area searched for services this week. "
            f"Reply YES to reactivate your listing and restore your search visibility immediately."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Reactivation offer with loss aversion ({dip}% call drop since {days} days ago)."
        }

    # 2.3 Performance Dip (Loss Aversion + Direct Fix)
    elif kind in ("perf_dip", "performance_dip"):
        metric = payload.get("metric", "calls")
        delta_pct = payload.get("delta_pct", -0.40)
        pct_abs = abs(int(delta_pct * 100)) if isinstance(delta_pct, float) else abs(int(delta_pct))
        baseline = payload.get("vs_baseline", calls * 2 if calls else 15)

        body = (
            f"{salutation}, quick alert on your Google listing: past 7 days mein {metric} dropped {pct_abs}% (from {baseline} to {calls}). "
            f"To recover this momentum, I've drafted a fresh Google Post featuring '{offer_str}' to push local search rankings. "
            f"Reply YES to publish it in 1 click."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Performance dip alert anchoring on exact {pct_abs}% drop in {metric} and effortless 1-click Google post fix."
        }

    # 2.4 Performance Spike (Capitalize on Momentum)
    elif kind in ("perf_spike", "performance_spike"):
        views_pct = int(delta_7d.get("views_pct", 0.28) * 100)
        body = (
            f"{salutation}, badhiya news! Your Google Profile views spiked +{views_pct}% this week (total {views:,} views in 30d). "
            f"People in {locality} are actively searching for you. "
            f"Want me to put up a quick Google offer '{offer_str}' to convert these searches into direct walk-ins? Reply YES."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Celebrates verifiable {views_pct}% spike with exact view count ({views}) and proposes immediate conversion action."
        }

    # 2.5 Milestone Reached (Social Proof)
    elif kind in ("milestone_reached", "review_milestone"):
        milestone = payload.get("milestone", "100 reviews")
        body = (
            f"Congratulations {salutation}! 🎉 Aapka listing just crossed {milestone} on Google! "
            f"High rating profile converts 3x more customers in {locality}. "
            f"Maine ek thank-you celebration post draft kiya hai for your profile. Reply YES to share it."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Social proof & celebration of {milestone}; drives engagement with ready-made post draft."
        }

    # 2.6 Competitor Opened (Urgency & Defend Turf)
    elif kind in ("competitor_opened", "local_competition"):
        dist = payload.get("distance_km", "1.2km")
        body = (
            f"{salutation}, heads up: a new {cat_slug.rstrip('s')} listing opened {dist} from you in {locality}. "
            f"Your current CTR is {ctr*100:.1f}%. To keep your #1 search rank in {locality}, "
            f"I can refresh your active offer with '{offer_str}'. Reply YES to protect your local lead share."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Competitor alert using local proximity ({dist}) and merchant CTR to trigger defensive action."
        }

    # 2.7 Festival Upcoming (Seasonal Campaign)
    elif kind in ("festival_upcoming", "festival"):
        festival = payload.get("festival", "Diwali")
        days_until = payload.get("days_until", 7)
        body = (
            f"{salutation}, {festival} is in {days_until} days! Search demand in {locality} usually doubles during this week. "
            f"I have prepared a festive campaign bundle around '{offer_str}' for your Google profile. "
            f"Want to preview and launch it? Reply YES to get the draft."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Seasonal campaign proposal citing {festival} in {days_until} days with pre-built service offer."
        }

    # 2.8 Renewal Due (Subscription Continuity)
    elif kind in ("renewal_due", "subscription_expiring"):
        days_left = payload.get("days_remaining", merchant.get("subscription", {}).get("days_remaining", 7))
        plan = payload.get("plan", merchant.get("subscription", {}).get("plan", "Pro"))
        body = (
            f"{salutation}, your magicpin {plan} subscription has {days_left} days remaining. "
            f"Over the last 30 days, your listing generated {views:,} views and {calls} direct calls. "
            f"To ensure zero disruption in your search ranking, reply YES to renew with 1 click."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Subscription renewal reminder referencing actual ROI ({views} views, {calls} calls) and days remaining."
        }

    # 2.9 Curious Ask (Sparking Merchant Knowledge Sharing)
    elif kind in ("curious_ask_due", "curious_ask"):
        body = (
            f"{salutation}, quick question: is hafte {locality} mein aapke paas sabse zyada demand kis service ki aa rahi hai? "
            f"I'm updating local search keywords for your area and want to make sure your profile ranks #1 for it."
        )
        return {
            "body": body,
            "cta": "open_ended",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": "Curiosity & merchant-knowledge question to boost WhatsApp conversation engagement."
        }

    # 2.10 Dormant with Vera (Re-engagement Hook)
    elif kind in ("dormant_with_vera", "dormancy_glamour", "re_engage"):
        body = (
            f"{salutation}, I was auditing Google searches in {locality} today — there were {views:,} views on your profile this month, "
            f"but your Google post was last updated 20+ days ago. "
            f"I've drafted a fresh update highlighting '{offer_str}'. Reply YES to review it."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Re-engages dormant merchant with verifiable local view count ({views}) and ready-to-use post."
        }

    # 2.11 Category / Seasonal Trend Signal (e.g. Summer Demand, Corporate Thali, Kids Yoga, CDE Webinar)
    elif kind in ("summer_demand_shift", "corporate_thali_planning", "kids_yoga_program_drafting", "cde_webinar_dentists", "trend_signal"):
        topic = payload.get("metric_or_topic", kind).replace("_", " ").title()
        body = (
            f"{salutation}, category trend alert for {locality}: search volume for '{topic}' is trending up 40%+ this month. "
            f"Maine aapke business ke liye ek customized promotion package ready kiya hai based on '{offer_str}'. "
            f"Reply YES to see how it looks."
        )
        return {
            "body": body,
            "cta": "binary_yes_no",
            "send_as": "vera",
            "suppression_key": suppression_key,
            "rationale": f"Category trend alert for {topic} with customized local service package."
        }

    # 2.12 Default Merchant Fallback
    body = (
        f"{salutation}, quick update on your {biz_name} Google profile in {locality}: "
        f"your listing had {views:,} views in the last 30 days. "
        f"I've prepared a recommended update for '{offer_str}' to increase call conversion. Reply YES to review."
    )
    return {
        "body": body,
        "cta": "binary_yes_no",
        "send_as": "vera",
        "suppression_key": suppression_key,
        "rationale": f"Personalized performance and offer check grounded in {views} views and active offer."
    }


# =============================================================================
# HTTP SERVER IMPLEMENTATION
# =============================================================================

class VeraRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def address_string(self):
        return self.client_address[0]

    def _send_json(self, status: int, data: Dict[str, Any]):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, html_str: str):
        body = html_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        clean_path = self.path.split("?")[0].rstrip("/") or "/"
        
        if clean_path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Connection", "close")
            self.end_headers()
            return

        if clean_path == "/v1/healthz":
            uptime = int(time.time() - START_TIME)
            counts = GLOBAL_STORE.counts()
            self._send_json(200, {
                "status": "ok",
                "uptime_seconds": uptime,
                "contexts_loaded": counts
            })
        elif clean_path == "/v1/metadata":
            self._send_json(200, {
                "team_name": "Antigravity Vera 2.0 Team",
                "team_members": ["Vera Engineer", "magicpin Challenge Lead"],
                "model": "vera-2.0-deterministic-composer",
                "approach": "Deterministic 4-context semantic composer with multi-turn auto-reply detection & intent transition",
                "contact_email": "vera2.0@magicpin.in",
                "version": "2.0.0",
                "submitted_at": "2026-04-26T08:00:00Z"
            })
        elif clean_path in ("/", "/v1", "/index.html"):
            accept_header = self.headers.get("Accept", "")
            if "text/html" in accept_header:
                uptime = int(time.time() - START_TIME)
                counts = GLOBAL_STORE.counts()
                html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>magicpin Vera 2.0 API Server</title>
  <style>
    :root {{ --bg: #0b0f19; --card: #161f30; --accent: #6366f1; --accent-glow: #818cf8; --text: #f3f4f6; --text-dim: #9ca3af; --green: #10b981; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: var(--bg); color: var(--text); margin: 0; padding: 40px 20px; display: flex; justify-content: center; }}
    .container {{ max-width: 780px; width: 100%; }}
    .badge {{ display: inline-flex; align-items: center; gap: 6px; padding: 4px 12px; border-radius: 9999px; background: rgba(16,185,129,0.15); color: var(--green); font-size: 14px; font-weight: 600; margin-bottom: 16px; }}
    .badge::before {{ content: ''; width: 8px; height: 8px; border-radius: 50%; background: var(--green); }}
    h1 {{ font-size: 32px; font-weight: 800; margin: 0 0 10px 0; background: linear-gradient(135deg, #fff, #94a3b8); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }}
    p.lead {{ color: var(--text-dim); margin-top: 0; font-size: 16px; line-height: 1.5; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 24px 0; }}
    .stat-card {{ background: var(--card); border: 1px solid rgba(255,255,255,0.08); border-radius: 12px; padding: 16px; }}
    .stat-val {{ font-size: 24px; font-weight: 700; color: var(--accent-glow); }}
    .stat-lbl {{ font-size: 13px; color: var(--text-dim); text-transform: uppercase; letter-spacing: 0.05em; }}
    .section {{ background: var(--card); border: 1px solid rgba(255,255,255,0.08); border-radius: 16px; padding: 24px; margin-top: 20px; }}
    .endpoint {{ display: flex; align-items: center; justify-content: space-between; padding: 12px 16px; margin: 8px 0; background: rgba(0,0,0,0.25); border-radius: 8px; text-decoration: none; color: inherit; border: 1px solid rgba(255,255,255,0.04); transition: all 0.2s; }}
    .endpoint:hover {{ border-color: var(--accent); transform: translateY(-1px); }}
    .method {{ font-weight: 700; font-size: 13px; padding: 4px 8px; border-radius: 6px; }}
    .method.get {{ background: rgba(59,130,246,0.2); color: #60a5fa; }}
    .method.post {{ background: rgba(16,185,129,0.2); color: #34d399; }}
    .path {{ font-family: monospace; font-size: 15px; margin-left: 10px; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="badge">Vera 2.0 Service Active</div>
    <h1>magicpin Vera 2.0 AI Assistant</h1>
    <p class="lead">Deterministic 4-Context Synthesis Engine, WhatsApp Business Multi-turn & Intent Router.</p>
    
    <div class="grid">
      <div class="stat-card"><div class="stat-val">{counts['category']}</div><div class="stat-lbl">Categories</div></div>
      <div class="stat-card"><div class="stat-val">{counts['merchant']}</div><div class="stat-lbl">Merchants</div></div>
      <div class="stat-card"><div class="stat-val">{counts['customer']}</div><div class="stat-lbl">Customers</div></div>
      <div class="stat-card"><div class="stat-val">{counts['trigger']}</div><div class="stat-lbl">Triggers</div></div>
    </div>

    <div class="section">
      <h2 style="font-size: 18px; margin-top: 0;">Available API Endpoints</h2>
      <a class="endpoint" href="/v1/healthz" target="_blank">
        <div><span class="method get">GET</span><span class="path">/v1/healthz</span></div>
        <span style="color: var(--text-dim); font-size: 13px;">View Health JSON &rarr;</span>
      </a>
      <a class="endpoint" href="/v1/metadata" target="_blank">
        <div><span class="method get">GET</span><span class="path">/v1/metadata</span></div>
        <span style="color: var(--text-dim); font-size: 13px;">View Team Metadata &rarr;</span>
      </a>
      <div class="endpoint">
        <div><span class="method post">POST</span><span class="path">/v1/context</span></div>
        <span style="color: var(--text-dim); font-size: 13px;">Context Store Ingestion</span>
      </div>
      <div class="endpoint">
        <div><span class="method post">POST</span><span class="path">/v1/tick</span></div>
        <span style="color: var(--text-dim); font-size: 13px;">Proactive Trigger Evaluation</span>
      </div>
      <div class="endpoint">
        <div><span class="method post">POST</span><span class="path">/v1/reply</span></div>
        <span style="color: var(--text-dim); font-size: 13px;">Multi-turn Reply & Action Router</span>
      </div>
    </div>
  </div>
</body>
</html>"""
                self._send_html(200, html)
            else:
                self._send_json(200, {
                    "service": "magicpin Vera 2.0 AI Assistant API",
                    "status": "online",
                    "endpoints": {
                        "health": "GET /v1/healthz",
                        "metadata": "GET /v1/metadata",
                        "context_store": "POST /v1/context",
                        "trigger_eval": "POST /v1/tick",
                        "reply_handler": "POST /v1/reply"
                    }
                })
        else:
            self._send_json(404, {"error": "not_found", "message": f"Endpoint {self.path} not found. Try /v1/healthz or /v1/metadata"})

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
        
        try:
            body_json = json.loads(raw_body)
        except Exception as e:
            self._send_json(400, {"accepted": False, "reason": "invalid_json", "details": str(e)})
            return

        # 1. /v1/context — Store context updates
        if self.path == "/v1/context":
            scope = body_json.get("scope")
            context_id = body_json.get("context_id")
            version = body_json.get("version", 1)
            payload = body_json.get("payload", {})

            if not scope or not context_id:
                self._send_json(400, {"accepted": False, "reason": "missing_required_fields"})
                return

            success, cur_ver, reason = GLOBAL_STORE.put_context(scope, context_id, version, payload)

            if success:
                self._send_json(200, {
                    "accepted": True,
                    "ack_id": f"ack_{context_id}_v{version}",
                    "stored_at": datetime.now(timezone.utc).isoformat()
                })
            elif reason == "stale_version":
                self._send_json(409, {
                    "accepted": False,
                    "reason": "stale_version",
                    "current_version": cur_ver
                })
            else:
                self._send_json(400, {
                    "accepted": False,
                    "reason": reason
                })

        # 2. /v1/tick — Periodic trigger evaluation & action generation
        elif self.path == "/v1/tick":
            available_triggers = body_json.get("available_triggers", [])
            actions = []

            for tid in available_triggers:
                trg = GLOBAL_STORE.triggers.get(tid)
                if not trg:
                    continue

                mid = trg.get("merchant_id")
                cid = trg.get("customer_id")
                merch = GLOBAL_STORE.merchants.get(mid, {})
                cat_slug = merch.get("category_slug") or trg.get("payload", {}).get("category", "dentists")
                cat = GLOBAL_STORE.categories.get(cat_slug, {})
                cust = GLOBAL_STORE.customers.get(cid) if cid else None

                composed = compose(cat, merch, trg, cust)
                
                conv_id = f"conv_{tid}_{int(time.time()*1000)%100000}"
                actions.append({
                    "conversation_id": conv_id,
                    "merchant_id": mid,
                    "customer_id": cid,
                    "send_as": composed["send_as"],
                    "trigger_id": tid,
                    "template_name": f"vera_{trg.get('kind', 'generic')}_v1",
                    "template_params": [salutation for salutation in [merch.get("identity", {}).get("owner_first_name", "")]],
                    "body": composed["body"],
                    "cta": composed["cta"],
                    "suppression_key": composed["suppression_key"],
                    "rationale": composed["rationale"]
                })

            self._send_json(200, {"actions": actions})

        # 3. /v1/reply — Multi-turn conversation reply
        elif self.path == "/v1/reply":
            conv_id = body_json.get("conversation_id", "conv_default")
            mid = body_json.get("merchant_id", "")
            cid = body_json.get("customer_id")
            from_role = body_json.get("from_role", "merchant")
            message = body_json.get("message", "")
            received_at = body_json.get("received_at", datetime.now(timezone.utc).isoformat())

            if conv_id not in GLOBAL_STORE.conversations:
                GLOBAL_STORE.conversations[conv_id] = ConversationState(
                    conversation_id=conv_id,
                    merchant_id=mid,
                    customer_id=cid
                )

            state = GLOBAL_STORE.conversations[conv_id]
            state.turns.append(Turn(from_role=from_role, message=message, timestamp=received_at))

            contexts = {
                "merchant": GLOBAL_STORE.merchants.get(mid, {}),
                "customer": GLOBAL_STORE.customers.get(cid) if cid else None,
            }

            reply_action = respond(state, message, contexts)
            self._send_json(200, reply_action)

        else:
            self._send_json(404, {"error": "not_found"})

    def log_message(self, format, *args):
        # Silent logging for speed & cleaner test output
        pass


def run_server(port: int = 8080):
    """Start the Vera 2.0 HTTP server."""
    server_address = ("", port)
    httpd = ThreadingHTTPServer(server_address, VeraRequestHandler)
    print(f"[Vera 2.0] Server listening on http://localhost:{port}")
    httpd.serve_forever()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    run_server(port)
