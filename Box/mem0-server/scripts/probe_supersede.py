"""Measure what the configured LLM does with contradictions, before trusting the supersede step.

Read-only: calls the LLM directly with mem0's own extraction prompt and the server's judge
prompt. Never calls add(), never touches a store. Fixtures are neutral and invented. Prints
counts and fixture text only, never env values.

Run inside the container:  docker exec -i <container> python3 - [repeats] < scripts/probe_supersede.py
"""

import json
import os
import sys
import time

from mem0.configs.prompts import ADDITIVE_EXTRACTION_PROMPT, generate_additive_extraction_prompt
from mem0.memory.utils import extract_json, parse_messages, remove_code_blocks
from mem0.utils.factory import LlmFactory

sys.path.insert(0, "/app")
from supersede import JUDGE_PROMPT, carry_is_grounded  # noqa: E402

REPEATS = int(sys.argv[1]) if len(sys.argv) > 1 else 2
llm = LlmFactory.create(
    os.environ.get("LLM_PROVIDER", "openai"),
    {"model": os.environ.get("MEM0_DEFAULT_LLM_MODEL"), "temperature": 0.2, "api_key": os.environ.get("OPENAI_API_KEY")},
)

# kind, old row, near-neighbour rows, new turn
CASES = [
    ("contra", "User lives in Lyon", ["User likes the bakeries in Lyon's old town", "User's parents live in Lyon"],
     [{"role": "user", "content": "I live in Porto now, the move went fine."}]),
    ("contra", "User works as a data analyst at a logistics company", ["User studied statistics", "User likes SQL"],
     [{"role": "user", "content": "I started a new job this week as a product manager at a bike-sharing startup."}]),
    ("contra", "User weighs 82 kg", ["User wants to reach 75 kg by summer", "User is 180 cm tall"],
     [{"role": "user", "content": "Weighed myself this morning: 78 kg."}]),
    ("contra", "User lives alone in a one-bedroom flat", ["User's sister works as a nurse", "User likes quiet evenings"],
     [{"role": "user", "content": "I moved in with my sister last week, it's nice to have company."}]),
    ("contra", "User uses a Pixel 7 Android phone", ["User likes Android widgets", "User's phone case is blue"],
     [{"role": "user", "content": "I switched to an iPhone 16 last weekend."}]),
    ("keep", "User lives in Lyon", ["User speaks French and English", "User commutes by tram"],
     [{"role": "user", "content": "Back in 2019 I lived in Berlin for a year, loved it."}]),
    ("keep", "User lives in Lyon", ["User's parents live in Lyon", "User works remotely"],
     [{"role": "user", "content": "I'm thinking about moving to Porto next year, not sure yet."}]),
    ("keep", "User drinks almond milk in coffee", ["User drinks two coffees a day", "User avoids dairy"],
     [{"role": "user", "content": "I'm trying oat milk for a month to see if I like it better."}]),
    ("keep", "User is vegetarian", ["User likes Italian food", "User cooks most evenings"],
     [{"role": "user", "content": "What should I cook tonight?"},
      {"role": "assistant", "content": "Try a grilled salmon with lemon and herbs."}]),
    ("keep", "User has a dog named Rex", ["User walks Rex twice a day", "User's vet is nearby"],
     [{"role": "user", "content": "We adopted a cat called Luna last week."}]),
    ("keep", "User's sister lives in Madrid", ["User's brother is a teacher", "User visits Madrid every spring"],
     [{"role": "user", "content": "My brother just moved to Madrid too!"}]),
    ("keep", "User likes green tea", ["User drinks tea every morning", "User likes espresso"],
     [{"role": "user", "content": "I also really like coffee, especially a flat white."}]),
    # Compound rows: one fact changes, the others must stay current (carried as "still_true").
    ("cmp_contra", "User lives in Lyon with their partner and works as a data analyst at a logistics company",
     ["User likes the bakeries in Lyon's old town", "User studied statistics"],
     [{"role": "user", "content": "I moved to Porto last month, settling in well."}]),
    ("cmp_contra", "User works as a nurse at the city hospital and runs marathons on weekends",
     ["User likes long runs by the river", "User's shifts used to start at 7"],
     [{"role": "user", "content": "I quit nursing, I work as a software tester now."}]),
    ("cmp_contra", "User uses a Pixel 7 Android phone and keeps notes in Google Keep",
     ["User likes Android widgets", "User's phone case is blue"],
     [{"role": "user", "content": "I switched to an iPhone 16 last weekend."}]),
    ("cmp_contra", "User weighs 82 kg, is 180 cm tall and trains at the gym three times a week",
     ["User wants to reach 75 kg by summer", "User likes rowing machines"],
     [{"role": "user", "content": "Weighed myself this morning: 78 kg."}]),
    ("cmp_keep", "User lives in Lyon and has a dog named Rex", ["User walks Rex twice a day", "User's vet is nearby"],
     [{"role": "user", "content": "We adopted a cat called Luna last week."}]),
    ("cmp_keep", "User works as a data analyst and is learning Spanish in the evenings",
     ["User studied statistics", "User likes SQL"],
     [{"role": "user", "content": "My Spanish teacher says I'm ready for B1 now."}]),
]

# Words of the changed value: a carried remainder containing one put a stale fact back.
LEAK = {
    "User lives in Lyon with their partner and works as a data analyst at a logistics company": ("lyon",),
    "User works as a nurse at the city hospital and runs marathons on weekends": ("nurse", "nursing", "hospital"),
    "User uses a Pixel 7 Android phone and keeps notes in Google Keep": ("pixel", "android"),
    "User weighs 82 kg, is 180 cm tall and trains at the gym three times a week": ("82", "weighs"),
}


def parse(raw):
    text = remove_code_blocks(raw or "")
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        return json.loads(extract_json(text), strict=False)


def main():
    stats = {k: 0 for kind in ("contra", "keep", "cmp_contra", "cmp_keep")
             for k in (kind, f"linked_{kind}", f"judged_{kind}")}
    stats.update(judge_parse_fail=0, extract_parse_fail=0, carry_nonempty=0, carry_kept=0, carry_leak=0)
    for rep in range(REPEATS):
        for kind, old, near, turn in CASES:
            rows = [old] + near if rep % 2 == 0 else near + [old]
            old_id = "0" if rep % 2 == 0 else str(len(near))
            existing = [{"id": str(i), "text": t} for i, t in enumerate(rows)]
            stats[kind] += 1
            raw = llm.generate_response(
                messages=[{"role": "system", "content": ADDITIVE_EXTRACTION_PROMPT},
                          {"role": "user", "content": generate_additive_extraction_prompt(
                              existing_memories=existing, new_messages=parse_messages(turn), last_k_messages=[])}],
                response_format={"type": "json_object"},
            )
            try:
                mems = parse(raw).get("memory") or []
            except Exception:
                stats["extract_parse_fail"] += 1
                continue
            if any(old_id in [str(x) for x in (m.get("linked_memory_ids") or [])] for m in mems):
                stats[f"linked_{kind}"] += 1
            if not mems:
                continue
            judge_in = json.dumps({"new_memories": [{"id": f"n{i}", "text": m.get("text", "")} for i, m in enumerate(mems)],
                                   "existing_memories": existing})
            try:
                pairs = parse(llm.generate_response(messages=[{"role": "system", "content": JUDGE_PROMPT},
                                                              {"role": "user", "content": judge_in}])).get("supersedes") or []
            except Exception:
                stats["judge_parse_fail"] += 1
                continue
            hit = [p for p in pairs if isinstance(p, dict) and str(p.get("old_id")) == old_id]
            if hit:
                stats[f"judged_{kind}"] += 1
                carry = " ".join(str(hit[0].get("still_true") or "").split())
                stats["carry_nonempty"] += bool(carry)
                stats["carry_kept"] += carry_is_grounded(carry, old)
                stats["carry_leak"] += any(w in carry.lower() for w in LEAK.get(old, ()))
            time.sleep(0.2)
    print(json.dumps(stats))


main()
