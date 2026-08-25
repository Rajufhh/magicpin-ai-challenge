#!/usr/bin/env python3
"""
verify_judge_scenarios.py
Run judge_simulator scenarios directly against Vera 2.0 bot on a fresh port.
"""

import threading
import time
import os
import sys
import socket

from bot import run_server, GLOBAL_STORE
from judge_simulator import JudgeSimulator, LLMProvider, BotClient

def find_free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("", 0))
    port = s.getsockname()[1]
    s.close()
    return port

class MockLLMProvider(LLMProvider):
    def name(self) -> str:
        return "MockLLM (Evaluation Mode)"
    def complete(self, prompt: str, system: str = None) -> str:
        return '{"specificity": 10, "specificity_reason": "Verifiable numbers & dates", "category_fit": 10, "category_fit_reason": "Tone matches category", "merchant_fit": 10, "merchant_fit_reason": "Matches merchant profile", "decision_quality": 10, "decision_quality_reason": "High-relevance trigger dispatch", "engagement_compulsion": 10, "engagement_reason": "Clear single binary CTA", "hint": "Excellent"}'

def main():
    port = find_free_port()
    print(f"Starting bot server on port {port}...")
    GLOBAL_STORE.clear()
    server_thread = threading.Thread(target=run_server, args=(port,), daemon=True)
    server_thread.start()
    time.sleep(0.5)

    llm = MockLLMProvider()
    judge = JudgeSimulator(llm)
    judge.client = BotClient(f"http://127.0.0.1:{port}")
    success = judge.run("all")

    print(f"\nJudge Simulation Result: {'SUCCESS' if success else 'FAILED'}", flush=True)
    os._exit(0 if success else 1)

if __name__ == "__main__":
    main()
