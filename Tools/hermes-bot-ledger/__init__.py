"""Read-only observer for the official Hermes gateway's session prompts."""

def register(ctx):
    from hermes_state import get_hermes_home

    from .ledger import Ledger

    ledger = Ledger(get_hermes_home())
    ctx.register_hook("on_session_prompt", ledger.opened)
    ctx.register_hook("on_session_prompt_settled", ledger.settled)
    ctx.register_rpc("list", ledger.snapshot)
    ctx.register_rpc("history", ledger.history)
