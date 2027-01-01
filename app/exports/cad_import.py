from __future__ import annotations

import base64
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import time
from pathlib import Path

CAD_SYSTEM_CHOICES = [
    ("none", "Deaktiviert"),
    ("mitcad", "MitCad"),
    ("solidcraft", "SolidCraft"),
    ("custom", "Benutzerdefiniertes CAD"),
]
CAD_SYSTEM_KEYS = {key for key, _ in CAD_SYSTEM_CHOICES}
CAD_SYSTEM_LABELS = dict(CAD_SYSTEM_CHOICES)


class CadImportError(RuntimeError):
    pass


def user_cad_config(user) -> dict:
    raw = getattr(user, "cad_config_json", None) or {}
    system = raw.get("system") if raw.get("system") in CAD_SYSTEM_KEYS else "none"
    command = str(raw.get("command") or "").strip()
    return {"system": system, "command": command}


def _contour_points(contour) -> list[tuple[float, float]]:
    geometry_data = contour.geometry_data or {}
    points: list[tuple[float, float]] = []
    for point in geometry_data.get("points_mm") or []:
        try:
            points.append((float(point[0]), float(point[1])))
        except (TypeError, ValueError, IndexError):
            continue
    return points


class _MitcadMcpClient:
    def __init__(self, command: list[str]):
        self.command = command
        self.process: subprocess.Popen | None = None
        self._next_id = 0

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def start(self) -> None:
        try:
            self.process = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            raise CadImportError(f"MitCad-CLI konnte nicht gestartet werden: {exc}") from exc
        try:
            self.request(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "tooltrace", "version": "1.0"},
                },
                timeout=20,
            )
            self._notify("notifications/initialized", {})
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        process = self.process
        self.process = None
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    def _send(self, payload: dict) -> None:
        if self.process is None or self.process.stdin is None:
            raise CadImportError("MitCad-Verbindung ist nicht gestartet.")
        try:
            self.process.stdin.write(json.dumps(payload) + "\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise CadImportError(f"MitCad-Verbindung fehlgeschlagen: {exc}") from exc

    def _notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict, *, timeout: float = 45) -> dict:
        if self.process is None or self.process.stdout is None:
            raise CadImportError("MitCad-Verbindung ist nicht gestartet.")
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            ready, _, _ = select.select([self.process.stdout], [], [], min(0.5, remaining))
            if not ready:
                if self.process.poll() is not None:
                    break
                continue
            line = self.process.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message.get("error") or {}
                raise CadImportError(str(error.get("message") or error))
            return message.get("result") or {}
        stderr = ""
        if self.process.poll() is not None and self.process.stderr is not None:
            try:
                stderr = self.process.stderr.read().strip()
            except OSError:
                stderr = ""
        details = f" ({stderr[:300]})" if stderr else ""
        raise CadImportError(f"MitCad hat nicht rechtzeitig geantwortet{details}.")

    def call_tool(self, name: str, arguments: dict, *, timeout: float = 45) -> dict:
        result = self.request(
            "tools/call",
            {"name": name, "arguments": arguments},
            timeout=timeout,
        )
        content = result.get("content") or []
        text_parts = [item.get("text", "") for item in content if item.get("type") == "text"]
        if result.get("isError"):
            message = "\n".join(part for part in text_parts if part) or "MitCad hat den Befehl abgelehnt."
            raise CadImportError(message)
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        for part in text_parts:
            if not part:
                continue
            try:
                return json.loads(part)
            except json.JSONDecodeError:
                return {"text": part}
        return result


class CadImportService:
    def import_contour_svg(self, *, user, tool, contour, svg_path: Path) -> dict:
        config = user_cad_config(user)
        system = config["system"]
        if system == "none":
            raise CadImportError("Es ist kein CAD-System konfiguriert.")
        svg_path = Path(svg_path).resolve()
        if not svg_path.is_file():
            raise CadImportError("Die erzeugte SVG-Datei wurde nicht gefunden.")
        if system == "mitcad":
            return self._import_mitcad(config["command"], tool=tool, contour=contour, svg_path=svg_path)
        if system == "solidcraft":
            return self._import_solidcraft(config["command"], svg_path=svg_path)
        return self._import_custom(config["command"], svg_path=svg_path)

    def import_model_stl(self, *, user, tool, stl_path: Path) -> dict:
        return self.import_model(
            user=user,
            tool=tool,
            model_path=stl_path,
            file_format="stl",
        )

    def import_model_step(self, *, user, tool, step_path: Path) -> dict:
        return self.import_model(
            user=user,
            tool=tool,
            model_path=step_path,
            file_format="step",
        )

    def import_model(self, *, user, tool, model_path: Path, file_format: str) -> dict:
        config = user_cad_config(user)
        system = config["system"]
        if system == "none":
            raise CadImportError("Es ist kein CAD-System konfiguriert.")
        file_format = (file_format or "").strip().lower()
        if file_format == "stp":
            file_format = "step"
        if file_format not in {"stl", "step"}:
            raise CadImportError("Bitte waehlen Sie STL oder STEP als Dateiformat.")
        model_path = Path(model_path).resolve()
        if not model_path.is_file():
            label = "STL" if file_format == "stl" else "STEP"
            raise CadImportError(f"Die erzeugte {label}-Datei wurde nicht gefunden.")
        if system == "mitcad":
            return self._import_mitcad_model(
                config["command"],
                tool=tool,
                model_path=model_path,
                file_format=file_format,
            )
        if system == "solidcraft":
            command = self._resolve_command(config["command"], "solidcraft")
        else:
            command = self._resolve_command(config["command"], "custom")
        self._launch_gui([*command, str(model_path)])
        return {
            "mode": "launch",
            "model_format": file_format,
            f"{file_format}_path": str(model_path),
        }

    def _split_command(self, value: str) -> list[str] | None:
        value = (value or "").strip()
        if not value:
            return None
        try:
            parts = shlex.split(value)
        except ValueError as exc:
            raise CadImportError("Der konfigurierte CAD-Befehl ist ungueltig.") from exc
        if not parts:
            return None
        first = Path(parts[0]).expanduser()
        parts[0] = str(first)
        return parts

    def _resolve_command(self, configured: str, system: str) -> list[str]:
        parts = self._split_command(configured)
        if parts is None:
            candidates: list[str | Path | None] = []
            if system == "mitcad":
                candidates = [
                    shutil.which("mitcad"),
                    shutil.which("mitcad-cli"),
                    Path.home() / "tools" / "mitcad" / "mitcad",
                ]
            elif system == "solidcraft":
                candidates = [shutil.which("solidcraft")]
            for candidate in candidates:
                if candidate is None:
                    continue
                path = Path(candidate).expanduser()
                if path.is_file() and os.access(path, os.X_OK):
                    parts = [str(path)]
                    break
        if parts is None:
            label = CAD_SYSTEM_LABELS.get(system, system)
            raise CadImportError(
                f"Kein Programm fuer {label} gefunden. Bitte in den Einstellungen einen Pfad angeben."
            )
        executable = parts[0]
        if not Path(executable).is_file():
            resolved = shutil.which(executable)
            if not resolved:
                label = CAD_SYSTEM_LABELS.get(system, system)
                raise CadImportError(
                    f"Das konfigurierte Programm fuer {label} wurde nicht gefunden: {executable}"
                )
            parts[0] = resolved
        if not os.access(parts[0], os.X_OK):
            raise CadImportError(f"Das konfigurierte Programm ist nicht ausfuehrbar: {parts[0]}")
        return parts

    def _mitcad_cli_base(self, command: list[str]) -> list[str]:
        executable_name = Path(command[0]).name.lower()
        if "mitcad-cli" in executable_name:
            return command
        return [*command, "cli"]

    def _mitcad_gui_command(self, command: list[str]) -> list[str]:
        executable = Path(command[0])
        if "mitcad-cli" in executable.name.lower():
            gui_name = executable.name.lower().replace("mitcad-cli", "mitcad")
            candidate = executable.with_name(gui_name)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return [str(candidate), *command[1:]]
            which_gui = shutil.which("mitcad")
            if which_gui:
                return [which_gui, *command[1:]]
            raise CadImportError(
                "MitCad ist nicht geoeffnet und die GUI-Anwendung wurde nicht gefunden."
            )
        return command

    def _import_mitcad(
        self,
        configured_command: str,
        *,
        tool,
        contour,
        svg_path: Path,
    ) -> dict:
        points = _contour_points(contour)
        if len(points) < 3:
            raise CadImportError("Die aktive Kontur enthaelt zu wenige Punkte.")
        command = self._resolve_command(configured_command, "mitcad")
        cli_base = self._mitcad_cli_base(command)
        instance = self._find_mitcad_instance(cli_base)
        if instance is not None:
            result = self._import_mitcad_live(
                cli_base,
                instance=instance,
                tool=tool,
                points=points,
            )
            return {"mode": "live_mcp", **result}
        return self._import_mitcad_via_file(
            command,
            cli_base=cli_base,
            tool=tool,
            points=points,
            svg_path=svg_path,
        )

    def _find_mitcad_instance(self, cli_base: list[str]) -> dict | None:
        try:
            completed = subprocess.run(
                [*cli_base, "mcp", "--list-instances"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if completed.returncode != 0:
            return None
        output = completed.stdout or ""
        start = output.find("{")
        end = output.rfind("}")
        if start == -1 or end == -1 or end < start:
            return None
        try:
            data = json.loads(output[start : end + 1])
        except json.JSONDecodeError:
            return None
        instances = data.get("instances") or []
        if not isinstance(instances, list):
            return None
        return instances[0] if instances else None

    def _extract_sketch_uid(self, result: object) -> str | None:
        found: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in {"uid", "sketch", "feature"} and isinstance(value, str):
                        if re.fullmatch(r"F[1-9][0-9]*", value):
                            found.append(value)
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, str) and re.fullmatch(r"F[1-9][0-9]*", node):
                found.append(node)

        walk(result)
        return found[0] if found else None

    def _import_mitcad_live(
        self,
        cli_base: list[str],
        *,
        instance: dict,
        tool,
        points: list[tuple[float, float]],
    ) -> dict:
        bridge = [*cli_base, "mcp", "--connect"]
        if instance.get("instance"):
            bridge.extend(["--instance", str(instance["instance"])])
        with _MitcadMcpClient(bridge) as client:
            new_doc = client.call_tool("document_new", {})
            document = new_doc.get("document") if isinstance(new_doc, dict) else None
            args = {"document": document} if document else {}
            sketch_name = f"ToolTrace {tool.name}".strip()
            create_result = client.call_tool(
                "model_command",
                {"command": {"cmd": "sketch.create", "plane": "xy", "name": sketch_name}, **args},
            )
            sketch_uid = self._extract_sketch_uid(create_result)
            if not sketch_uid:
                raise CadImportError("MitCad hat keine Skizze fuer die Kontur angelegt.")
            segments = [
                (points[index], points[(index + 1) % len(points)])
                for index in range(len(points))
            ]
            chunk_size = 400
            for offset in range(0, len(segments), chunk_size):
                commands = [
                    {
                        "cmd": "sketch.add_line",
                        "sketch": sketch_uid,
                        "start": [round(start[0], 4), round(start[1], 4)],
                        "end": [round(end[0], 4), round(end[1], 4)],
                    }
                    for start, end in segments[offset : offset + chunk_size]
                ]
                client.call_tool("model_command", {"command": commands, **args})
        return {"document": document, "sketch": sketch_uid}

    def _mitcad_script(self, tool, points: list[tuple[float, float]]) -> list[dict]:
        script: list[dict] = [
            {"cmd": "sketch.create", "plane": "xy", "name": f"ToolTrace {tool.name}".strip()}
        ]
        for index, start in enumerate(points):
            end = points[(index + 1) % len(points)]
            script.append(
                {
                    "cmd": "sketch.add_line",
                    "sketch": "F1",
                    "start": [round(start[0], 4), round(start[1], 4)],
                    "end": [round(end[0], 4), round(end[1], 4)],
                }
            )
        return script

    def _import_mitcad_via_file(
        self,
        command: list[str],
        *,
        cli_base: list[str],
        tool,
        points: list[tuple[float, float]],
        svg_path: Path,
    ) -> dict:
        design_path = svg_path.with_suffix(".mitcad")
        script = self._mitcad_script(tool, points)
        try:
            completed = subprocess.run(
                [*cli_base, "run", "-", "--save", str(design_path), "--json"],
                input=json.dumps(script),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CadImportError(f"MitCad-Design konnte nicht erzeugt werden: {exc}") from exc
        if completed.returncode != 0 or not design_path.is_file():
            message = (completed.stderr or completed.stdout or "").strip()
            raise CadImportError(
                "MitCad-Design konnte nicht erzeugt werden"
                + (f": {message[:300]}" if message else ".")
            )
        gui_command = self._mitcad_gui_command(command)
        self._launch_gui([*gui_command, "--open", str(design_path)])
        return {"mode": "launch", "design_path": str(design_path)}

    def _import_mitcad_model(
        self,
        configured_command: str,
        *,
        tool,
        model_path: Path,
        file_format: str,
    ) -> dict:
        command = self._resolve_command(configured_command, "mitcad")
        cli_base = self._mitcad_cli_base(command)
        instance = self._find_mitcad_instance(cli_base)
        raw = model_path.read_bytes()
        if instance is not None and len(raw) <= 4 * 1024 * 1024:
            result = self._import_mitcad_model_live(
                cli_base,
                instance=instance,
                tool=tool,
                model_path=model_path,
                raw=raw,
                file_format=file_format,
            )
            return {"mode": "live_mcp", "model_format": file_format, **result}
        return self._import_mitcad_model_via_file(
            command,
            cli_base=cli_base,
            model_path=model_path,
            file_format=file_format,
        )

    def _import_mitcad_model_live(
        self,
        cli_base: list[str],
        *,
        instance: dict,
        tool,
        model_path: Path,
        raw: bytes,
        file_format: str,
    ) -> dict:
        bridge = [*cli_base, "mcp", "--connect"]
        if instance.get("instance"):
            bridge.extend(["--instance", str(instance["instance"])])
        with _MitcadMcpClient(bridge) as client:
            new_doc = client.call_tool("document_new", {})
            document = new_doc.get("document") if isinstance(new_doc, dict) else None
            args = {
                "data": base64.b64encode(raw).decode("ascii"),
                "filename": model_path.name,
                "name": f"ToolTrace {tool.name} 3D".strip(),
            }
            if file_format == "stl":
                args["unit_mm"] = 1
            if document:
                args["document"] = document
            client.call_tool("model_import", args, timeout=90)
        return {"document": document}

    def _import_mitcad_model_via_file(
        self,
        command: list[str],
        *,
        cli_base: list[str],
        model_path: Path,
        file_format: str,
    ) -> dict:
        design_path = model_path.with_suffix(".mitcad")
        try:
            completed = subprocess.run(
                [*cli_base, "import", str(model_path), "--save", str(design_path), "--json"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CadImportError(f"MitCad-Design konnte nicht erzeugt werden: {exc}") from exc
        if completed.returncode != 0 or not design_path.is_file():
            message = (completed.stderr or completed.stdout or "").strip()
            raise CadImportError(
                "MitCad-Design konnte nicht erzeugt werden"
                + (f": {message[:300]}" if message else ".")
            )
        gui_command = self._mitcad_gui_command(command)
        self._launch_gui([*gui_command, "--open", str(design_path)])
        return {
            "mode": "launch",
            "model_format": file_format,
            f"{file_format}_path": str(model_path),
            "design_path": str(design_path),
        }

    def _import_solidcraft(self, configured_command: str, *, svg_path: Path) -> dict:
        command = self._resolve_command(configured_command, "solidcraft")
        self._launch_gui([*command, str(svg_path)])
        return {"mode": "launch", "svg_path": str(svg_path)}

    def _import_custom(self, configured_command: str, *, svg_path: Path) -> dict:
        command = self._resolve_command(configured_command, "custom")
        self._launch_gui([*command, str(svg_path)])
        return {"mode": "launch", "svg_path": str(svg_path)}

    def _launch_gui(self, command: list[str]) -> None:
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise CadImportError(f"CAD-Anwendung konnte nicht gestartet werden: {exc}") from exc
