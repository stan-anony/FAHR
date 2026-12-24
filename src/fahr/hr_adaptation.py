from pathlib import Path

DOMAINS = ("spreadsheetbench", "uspto", "appworld")


def adapted_teacher_suffix(domain: str) -> str:
    if domain not in DOMAINS:
        raise ValueError(f"Unsupported retained-harness domain: {domain}")
    prompts = Path(__file__).with_name("prompts")
    paths = [
        prompts / "harness_teacher_hr_common_suffix.md",
        prompts / f"harness_teacher_{domain}_hr_suffix.md",
    ]
    return "\n\n".join(path.read_text(encoding="utf-8").strip() for path in paths) + "\n"
