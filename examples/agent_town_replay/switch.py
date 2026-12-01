"""Continue an accepted first round in the same trial with another model."""

import argparse
import json
from pathlib import Path

from self_improve.agent import host_proposer
from self_improve.engine import Engine

FEEDBACK = (
    "保留本次采纳的恢复路径、错误提示及原有空状态提示。"
    "同一次读取未返回前，连续激活回放只应发一次请求。请求结束后可以再次使用回放。"
)


def continue_trial(directory, model):
    trial = Engine(directory)
    trial.review(1, None)
    trial.signal("replay-click-while-loading", "feedback", FEEDBACK)
    propose = host_proposer("codex", model)

    def record(context, timeout):
        print(
            json.dumps(
                {
                    "model": model,
                    "protected_checks": context["protected_checks"],
                    "previous_round": context["previous_round"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return propose(context, timeout)

    with trial.controller():
        while trial.step(record):
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    continue_trial(args.state, args.model)
