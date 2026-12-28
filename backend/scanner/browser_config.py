import os


def get_chromium_launch_args() -> list[str]:
    """
    Return Chromium launch flags.

    --no-sandbox is disabled by default for safer isolation when rendering
    untrusted sites. Only set PLAYWRIGHT_NO_SANDBOX=true in constrained
    container environments that lack user-namespace / seccomp support.
    """
    args = ["--disable-dev-shm-usage"]
    if os.getenv("PLAYWRIGHT_NO_SANDBOX", "false").lower() in ("1", "true", "yes"):
        args.append("--no-sandbox")
    return args
