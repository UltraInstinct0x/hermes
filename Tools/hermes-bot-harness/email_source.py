from dataclasses import dataclass


@dataclass(frozen=True)
class EmailSource:
    requested: bool = False
    folder: str = ""
    credential_ref: str = ""

    @classmethod
    def from_config(cls, value):
        if not isinstance(value, dict):
            return cls()
        folder, ref = value.get("folder"), value.get("credential_ref")
        return cls(value.get("enabled") is True, folder if isinstance(folder, str) else "",
                   ref if isinstance(ref, str) else "")

    def status(self) -> str:
        if not self.requested:
            return "disabled"
        if not self.folder.strip() or not self.credential_ref.strip():
            return "not_configured"
        return "stub_no_reader"
