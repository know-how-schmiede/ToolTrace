from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path


class ExternalEditorError(RuntimeError):
    pass


def user_editor_config(user) -> dict:
    raw = getattr(user, "editor_config_json", None) or {}
    return {
        "image_editor": str(raw.get("image_editor") or "").strip(),
        "vector_editor": str(raw.get("vector_editor") or "").strip(),
    }


class ExternalEditorService:
    image_editor_candidates = ("gimp", "gimp-console", "krita", "pinta")
    vector_editor_candidates = ("inkscape", "dia", "xfig")

    def launch_image_editor(self, *, user, file_path: str | Path) -> list[str]:
        config = user_editor_config(user)
        return self._launch(
            configured=config["image_editor"],
            candidates=self.image_editor_candidates,
            label="Grafikprogramm",
            file_path=file_path,
        )

    def launch_vector_editor(self, *, user, file_path: str | Path) -> list[str]:
        config = user_editor_config(user)
        return self._launch(
            configured=config["vector_editor"],
            candidates=self.vector_editor_candidates,
            label="Vektorzeichenprogramm",
            file_path=file_path,
        )

    def _launch(
        self,
        *,
        configured: str,
        candidates: tuple[str, ...],
        label: str,
        file_path: str | Path,
    ) -> list[str]:
        path = Path(file_path).resolve()
        if not path.is_file():
            raise ExternalEditorError(f"Die zu bearbeitende Datei wurde nicht gefunden: {path.name}")
        if configured:
            try:
                parts = shlex.split(configured)
            except ValueError as exc:
                raise ExternalEditorError(f"Der konfigurierte Befehl fuer {label} ist ungueltig.") from exc
            if not parts:
                raise ExternalEditorError(f"Fuer {label} ist kein Befehl konfiguriert.")
            executable = str(Path(parts[0]).expanduser())
            if not Path(executable).is_file():
                resolved = shutil.which(executable)
                if not resolved:
                    raise ExternalEditorError(
                        f"Das konfigurierte Programm fuer {label} wurde nicht gefunden: {executable}"
                    )
                executable = resolved
            if not os.access(executable, os.X_OK):
                raise ExternalEditorError(f"Das konfigurierte Programm ist nicht ausfuehrbar: {executable}")
            if any("{file}" in part for part in parts):
                command = [
                    executable if index == 0 else part.replace("{file}", str(path))
                    for index, part in enumerate(parts)
                ]
            else:
                command = [executable, *parts[1:], str(path)]
        else:
            executable = next(
                (shutil.which(candidate) for candidate in candidates if shutil.which(candidate)),
                None,
            )
            if not executable:
                raise ExternalEditorError(
                    f"Kein {label} gefunden. Bitte in den Einstellungen einen Befehl konfigurieren."
                )
            command = [executable, str(path)]
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise ExternalEditorError(f"{label} konnte nicht gestartet werden: {exc}") from exc
        return command
