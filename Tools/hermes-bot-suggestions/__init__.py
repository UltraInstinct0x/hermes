from .core import handle_command


def register(ctx):
    ctx.register_command(
        "neo-suggestions",
        handler=handle_command,
        args_hint="<command> <json>",
        description="Routines suggestions catalog",
    )
