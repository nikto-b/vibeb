#!/usr/bin/env python3
"""
vibeb — Vibe Builder
A build system that delegates all decisions to an LLM.
Because why write build scripts when you can vibe-check your project?
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple, Optional
import requests
from tqdm import tqdm
import os
import stat

# Опциональный импорт magic - не падаем если библиотека недоступна
try:
    import magic
    HAS_MAGIC = True
except (ImportError, OSError):
    HAS_MAGIC = False
    magic = None


class VibebBuilder:
    def __init__(
        self,
        project_dir: Path,
        artifacts_dir: Path,
        retries: int = 3,
        model: str = "llama3",
        ollama_host: str = "http://host.docker.internal:11434",
        vibe_level: int = 7,
    ):
        self.project_dir = project_dir.resolve()
        self.artifacts_dir = artifacts_dir.resolve()
        self.retries = retries
        self.model = model
        self.ollama_url = f"{ollama_host.rstrip('/')}/api/generate"
        self.vibe_level = vibe_level

        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self._check_ollama()

    def _check_ollama(self):
        try:
            resp = requests.get(f"{self.ollama_url.rsplit('/', 1)[0]}/tags", timeout=5)
            if resp.status_code != 200:
                raise ConnectionError("Ollama API unreachable")
            models = [m["name"] for m in resp.json().get("models", [])]
            if self.model not in models:
                print(f"⚠️  Model {self.model} not found. Available: {', '.join(models[:5])}")
                print("🔮 Pulling model... (this may take a while)")
                requests.post(
                    f"{self.ollama_url.rsplit('/', 1)[0]}/pull",
                    json={"name": self.model},
                    timeout=300,
                )
        except Exception as e:
            print(f"💥 Cannot connect to Ollama: {e}")
            print("💡 Hint: Start Ollama on host: `ollama serve`")
            sys.exit(1)

    def _vibe_print(self, msg: str, vibe: int = 5):
        prefix = "✨" * min(vibe, self.vibe_level)
        print(f"{prefix} {msg}")

    def _query_ollama(self, prompt: str, stage: str = "analysis") -> str:
        self._vibe_print(f"🔮 Consulting the oracle ({stage})...", vibe=7)
        try:
            resp = requests.post(
                self.ollama_url,
                json={
                    "model": self.model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"temperature": 0.3 + (self.vibe_level * 0.05)},
                },
                timeout=120,
            )
            resp.raise_for_status()
            result = resp.json()
            answer = result.get("response", "").strip()
            self._vibe_print(f"🧠 Oracle responded ({len(answer)} chars)", vibe=6)
            return answer
        except Exception as e:
            self._vibe_print(f"💥 Oracle is silent: {e}", vibe=3)
            raise

    def _gather_project_info(self) -> str:
        self._vibe_print("🌀 Scanning project structure...", vibe=8)

        # Collect file structure (limited depth)
        file_tree = []
        for root, dirs, files in os.walk(self.project_dir):
            rel_path = Path(root).relative_to(self.project_dir)
            depth = len(rel_path.parts) if rel_path != Path(".") else 0
            if depth > 3:
                dirs[:] = []
                continue
            for f in sorted(files)[:5]:
                file_tree.append(str(rel_path / f) if rel_path != Path(".") else f)

        # Read key build/configuration files
        key_files = []
        build_files = [
            "Makefile", "CMakeLists.txt", "meson.build", "configure",
            "package.json", "package-lock.json", "yarn.lock",
            "pom.xml", "build.gradle", "settings.gradle",
            "Cargo.toml", "Cargo.lock",
            "go.mod", "go.sum",
            "requirements.txt", "setup.py", "pyproject.toml", "setup.cfg",
            ".gitmodules", "Dockerfile",
        ]
        for fname in build_files:
            fpath = self.project_dir / fname
            if fpath.is_file() and fpath.stat().st_size < 10000:
                try:
                    content = fpath.read_text(encoding="utf-8", errors="ignore")[:500]
                    key_files.append(f"--- {fname} ---\n{content}\n")
                except Exception:
                    continue

        # Detect language hints from file extensions
        extensions = set()
        for f in file_tree:
            ext = Path(f).suffix.lower()
            if ext:
                extensions.add(ext)

        info = f"""
Project name: {self.project_dir.name}
Detected file extensions: {', '.join(sorted(extensions)) if extensions else 'none'}

Directory structure (truncated):
{chr(10).join(file_tree[:40])}

Key build/configuration files:
{chr(10).join(key_files) if key_files else 'No standard build files detected'}
        """.strip()

        if len(info) > 8000:
            info = info[:8000] + "\n... (truncated due to context limits)"

        return info

    def _parse_commands(self, text: str) -> List[str]:
        """Extract executable commands from LLM response with strict validation"""
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        commands = []
        in_code_block = False

        for line in lines:
            # Handle code blocks
            if line.startswith("```"):
                in_code_block = not in_code_block
                continue
            if not in_code_block and not line.startswith("$ "):
                continue

            # Clean command
            cmd = line.lstrip("$ `").rstrip("`").strip()
            if not cmd or cmd.startswith("#") or cmd.startswith("//"):
                continue

            # Skip obviously bad commands
            if any(x in cmd.lower() for x in [
                "sudo", "rm -rf", "dd ", "mkfs", "chmod 777", "curl | sh"
            ]):
                continue

            # Skip pure copy commands that just duplicate source tree
            if "cp -r" in cmd and (". *" in cmd or "/project" in cmd or "/source" in cmd.lower()):
                continue

            # Require actual build operations
            build_keywords = [
                "make", "cmake", "meson", "ninja", "gcc", "g++", "clang",
                "npm run", "npm build", "yarn build", "webpack",
                "mvn package", "gradle build", "cargo build",
                "python setup.py", "pip install", "poetry build",
                "go build", "rustc",
            ]
            if any(kw in cmd for kw in build_keywords) or "&&" in cmd or "&&" in cmd:
                commands.append(cmd)

        # Fallback: if no build commands detected, add minimal build sequence
        if not commands:
            return [
                "ls -la",
                "find . -type f -name '*.c' -o -name '*.cpp' -o -name '*.py' -o -name '*.js' | head -10",
            ]

        return commands[:8]  # Limit to 8 commands

    def _run_commands(
        self, commands: List[str], cwd: Path, timeout: int = 120, log_prefix: str = "cmd"
    ) -> Tuple[int, str]:
        log_path = self.artifacts_dir / f"{log_prefix}.log"
        output_lines = []
        exit_code = 0

        self._vibe_print(f"🌀 Executing {len(commands)} command(s)...", vibe=9)
        with open(log_path, "w", encoding="utf-8") as log_file:
            for i, cmd in enumerate(commands, 1):
                self._vibe_print(f"⚡ [{i}/{len(commands)}] {cmd}", vibe=4)
                log_file.write(f"\n=== Command {i}: {cmd} ===\n")
                log_file.flush()

                try:
                    # Always ensure artifacts dir exists before build
                    if i == 1:
                        (self.artifacts_dir).mkdir(parents=True, exist_ok=True)

                    proc = subprocess.run(
                        cmd,
                        shell=True,
                        cwd=cwd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        timeout=timeout,
                        env={
                            **os.environ,
                            "ARTIFACTS_DIR": str(self.artifacts_dir),
                            "PATH": f"/usr/local/bin:/usr/bin:/bin:{os.environ.get('PATH', '')}",
                        },
                    )
                    log_file.write(proc.stdout)
                    output_lines.append(proc.stdout)
                    if proc.returncode != 0:
                        exit_code = proc.returncode
                        self._vibe_print(f"⚠️  Command failed with code {proc.returncode}", vibe=2)
                except subprocess.TimeoutExpired as e:
                    log_file.write(f"⚠️ Timeout ({timeout}s)\n{e.output or ''}")
                    output_lines.append(f"Timeout: {e}")
                    exit_code = 124
                except Exception as e:
                    log_file.write(f"💥 Error: {e}\n")
                    output_lines.append(f"Error: {e}")
                    exit_code = 1

                log_file.flush()

        full_output = "\n".join(output_lines)[:6000]
        self._vibe_print(f"📝 Log saved: {log_path.name}", vibe=5)
        return exit_code, full_output



    def _detect_artifacts(self) -> List[Path]:
        """Find likely build artifacts in project or artifacts dir.
        Detects by extension patterns AND by executable signature/permissions."""
        candidates = set()
        search_dirs = [self.project_dir, self.artifacts_dir]
    
        # 1. Поиск по паттернам (как было)
        patterns = [
            "*.exe", "*.out", "*.bin", "*.elf",  # Binaries
            "*.so", "*.dylib", "*.dll",          # Libraries
            "*.jar", "*.war", "*.ear",           # JVM
            "*.whl", "*.tar.gz", "*.zip",        # Packages
            "dist/*", "build/*", "target/*",     # Build dirs
            "*.js", "*.min.js", "*.bundle.js",   # JS bundles
        ]
    
        for base in search_dirs:
            if not base.exists():
                continue
    
            for pattern in patterns:
                try:
                    if "*" in pattern:
                        for p in base.rglob(pattern):
                            if self._is_valid_artifact(p):
                                candidates.add(p.resolve())
                    else:
                        p = base / pattern
                        if self._is_valid_artifact(p):
                            candidates.add(p.resolve())
                except (PermissionError, OSError):
                    continue  # Пропускаем недоступные пути

        # 2. Дополнительный проход: поиск исполняемых файлов без расширения
        for base in search_dirs:
            if not base.exists():
                continue

            try:
                for p in base.rglob("*"):
                    if not p.is_file() or p.stat().st_size <= 1024:
                        continue

                    # Пропускаем уже найденные по паттернам
                    if p.resolve() in candidates:
                        continue

                    # Проверяем по биту исполнения (Unix) ИЛИ по сигнатуре файла
                    if self._is_executable_file(p):
                        candidates.add(p.resolve())
            except (PermissionError, OSError):
                continue

        # Сортируем по времени модификации (новые первыми), ограничиваем 10 результатами
        return sorted(candidates, key=lambda x: x.stat().st_mtime, reverse=True)[:10]


    def _is_valid_artifact(self, path: Path) -> bool:
        """Базовая валидация артефакта: файл + минимальный размер."""
        try:
            return path.is_file() and path.stat().st_size > 1024
        except (OSError, FileNotFoundError):
            return False


    def _is_executable_file(self, path: Path) -> bool:
        """Определяет исполняемый файл по:
        1. Биту исполнения (Unix)
        2. Сигнатуре файла через magic (ELF, PE, Mach-O)
        """
        try:
            # Пропускаем явно неисполняемые типы
            if path.suffix.lower() in {'.txt', '.md', '.log', '.json', '.xml', '.yml', '.yaml', '.py', '.sh'}:
                return False
    
            st = path.stat()

            # 1. Проверка бита исполнения (только для Unix-подобных систем)
            if os.name != 'nt' and (st.st_mode & stat.S_IXUSR):
                return True

            # 2. Проверка сигнатуры через python-magic (работает кроссплатформенно)
            if HAS_MAGIC:
                try:
                    file_type = magic.from_file(str(path), mime=False)
                    # Ищем ключевые слова, характерные для исполняемых файлов
                    exec_signatures = [
                        'ELF', 'PE32', 'Mach-O', 'executable', 'shared object',
                        'MS-DOS executable', 'COM executable'
                    ]
                    if any(sig in file_type for sig in exec_signatures):
                        return True
                except Exception:
                    pass  # Игнорируем ошибки magic
    
            # 3. Эвристика для Windows: файлы без расширения в папках сборки
            if os.name == 'nt' and not path.suffix:
                parent_name = path.parent.name.lower()
                if parent_name in {'bin', 'build', 'dist', 'target', 'release', 'debug'}:
                    return st.st_size > 10240  # >10KB как индикатор бинарника
    
            return False
        except (OSError, FileNotFoundError):
            return False

    def build(self) -> bool:
        self._vibe_print(f"🚀 Starting VibeB v1.0 (vibe level: {self.vibe_level}/10)", vibe=10)
        self._vibe_print(f"📂 Project: {self.project_dir}", vibe=6)
        self._vibe_print(f"📦 Artifacts: {self.artifacts_dir}", vibe=6)
        self._vibe_print(f"🔄 Max retries: {self.retries}", vibe=7)

        # === STAGE 1: Project analysis ===
        project_info = self._gather_project_info()
        analysis_prompt = f"""
You are an expert build system analyzer. Analyze the project structure below and determine:

1. Primary programming language(s)
2. Build system or framework in use (Make, CMake, Maven, npm, Cargo, etc.)
3. Required dependencies or tools
4. Expected output artifacts (executables, libraries, packages)

Then provide 3-5 diagnostic commands to gather more information about the build process.
Commands must be safe, non-destructive shell commands (bash).
Do NOT suggest commands that modify source files or require sudo.

Output ONLY the commands, one per line, without numbering or explanations.

Project structure:
{project_info}
        """.strip()

        analysis_resp = self._query_ollama(analysis_prompt, stage="analysis")
        analysis_cmds = self._parse_commands(analysis_resp)

        if not analysis_cmds:
            self._vibe_print("🤔 Oracle provided no analysis commands. Using defaults...", vibe=3)
            analysis_cmds = ["ls -la", "find . -type f \\( -name 'Makefile' -o -name 'CMakeLists.txt' -o -name 'package.json' -o -name 'pom.xml' \\) 2>/dev/null | head -10"]

        _, analysis_output = self._run_commands(analysis_cmds, self.project_dir, timeout=30, log_prefix="analysis")

        # === STAGE 2: Build with retries ===
        last_build_output = ""
        for attempt in range(1, self.retries + 1):
            self._vibe_print(f"\n{'='*50}", vibe=1)
            self._vibe_print(f"💫 Build attempt #{attempt}/{self.retries}", vibe=8)
            self._vibe_print(f"{'='*50}\n", vibe=1)

            if attempt == 1:
                build_prompt = f"""
You are a build system expert. Based on the analysis below, generate a sequence of shell commands to BUILD this project.

CRITICAL REQUIREMENTS:
- Use the project's NATIVE build system (make, cmake, npm, mvn, cargo, etc.)
- Install dependencies locally WITHOUT sudo (use --user, npm install --prefix, etc.)
- Compile source code into binaries/libraries/packages
- Place FINAL artifacts in: {self.artifacts_dir}
- NEVER just copy source files as "artifacts" — actual compilation/build is required
- If build tools are missing, install them locally first (e.g., npm install, pip install --user)

EXPECTED ARTIFACT TYPES BY LANGUAGE:
- C/C++: executables (.out, .exe), shared libraries (.so, .dll)
- Java: JAR/WAR files in target/ or build/libs/
- Python: wheel (.whl) or source distribution via `python -m build`
- JavaScript: bundled JS in dist/ via webpack/vite/rollup
- Rust: binary in target/release/ via `cargo build --release`
- Go: executable via `go build`

Analysis results:
{analysis_output[:4000]}

Output ONLY executable commands, one per line, without explanations or numbering.
Example valid sequence:
npm install --prefix /tmp/build
npm run build --prefix /tmp/build
cp -r /tmp/build/dist/* {self.artifacts_dir}/
        """.strip()
            else:
                build_prompt = f"""
Previous build attempt #{attempt-1} FAILED with exit code != 0.
Diagnose the failure and generate corrected build commands.

Failure output (truncated):
{last_build_output[:3000]}

Project analysis:
{analysis_output[:3000]}

Requirements:
- Fix the error shown above
- Still use native build tools (make/cmake/npm/mvn/cargo/etc.)
- Produce REAL compiled artifacts (not copied sources)
- Place final artifacts in: {self.artifacts_dir}

Output ONLY corrected commands, one per line.
        """.strip()

            build_resp = self._query_ollama(build_prompt, stage=f"build attempt {attempt}")
            build_cmds = self._parse_commands(build_resp)

            if not build_cmds:
                self._vibe_print("🤖 Oracle provided no build commands. Generating fallback sequence...", vibe=4)
                # Smart fallback based on detected files
                fallback_cmds = [
                    f"mkdir -p {self.artifacts_dir}",
                    "if [ -f package.json ]; then npm install && npm run build 2>&1 && cp -r dist/* {self.artifacts_dir}/ 2>/dev/null || true; fi",
                    "if [ -f Makefile ]; then make 2>&1 && find . -type f -executable -name '*.out' -o -name '*.exe' | head -1 | xargs -I {{}} cp {{}} {self.artifacts_dir}/ 2>/dev/null || true; fi",
                    "if [ -f pom.xml ]; then mvn package -DskipTests 2>&1 && find target -name '*.jar' | head -1 | xargs -I {{}} cp {{}} {self.artifacts_dir}/ 2>/dev/null || true; fi",
                ]
                build_cmds = [cmd.format(artifacts_dir=self.artifacts_dir) for cmd in fallback_cmds]

            exit_code, last_build_output = self._run_commands(
                build_cmds, self.project_dir, timeout=180, log_prefix=f"build_attempt_{attempt}"
            )

            # Check for actual artifacts
            artifacts = self._detect_artifacts()
            if exit_code == 0 and artifacts:
                self._vibe_print("\n🎉 BUILD SUCCESSFUL! Artifacts detected:", vibe=10)
                for art in artifacts[:5]:
                    size_mb = art.stat().st_size / (1024 * 1024)
                    rel_path = art.relative_to(self.artifacts_dir) if self.artifacts_dir in art.parents else art
                    self._vibe_print(f"  📦 {rel_path} ({size_mb:.2f} MB)", vibe=9)
                (self.artifacts_dir / "BUILD_SUCCESS.txt").write_text(
                    f"Built with Vibeb v1.0\nAttempt: {attempt}\nVibe level: {self.vibe_level}/10\nArtifacts: {len(artifacts)}\n"
                )
                return True
            elif exit_code == 0:
                self._vibe_print("⚠️  Build exited successfully but NO ARTIFACTS detected", vibe=4)

            self._vibe_print(f"💥 Attempt #{attempt} failed (exit code: {exit_code})", vibe=3)
            if attempt < self.retries:
                nap_time = 3 + (self.vibe_level * 0.7)
                self._vibe_print(f"😴 Letting oracle recalibrate vibes ({nap_time:.1f}s)...", vibe=2)
                time.sleep(nap_time)

        self._vibe_print("\n💀 All attempts exhausted. Vibe energy depleted.", vibe=1)
        self._vibe_print("💡 Try increasing vibe level: --vibe-level 10", vibe=5)
        return False


def main():
    parser = argparse.ArgumentParser(
        description="vibeb — build projects via LLM-powered vibe analysis",
        epilog="Example: docker run -v $(pwd):/project -v $(pwd)/dist:/artifacts vibeb --project /project --artifacts /artifacts",
    )
    parser.add_argument("--project", required=True, help="Project source directory")
    parser.add_argument("--artifacts", required=True, help="Output directory for build artifacts")
    parser.add_argument("--retries", type=int, default=3, help="Max build attempts (default: 3)")
    parser.add_argument("--model", default="llama3", help="Ollama model name (default: llama3)")
    parser.add_argument(
        "--ollama-host",
        default="http://host.docker.internal:11434",
        help="Ollama API endpoint (default: http://host.docker.internal:11434)",
    )
    parser.add_argument(
        "--vibe-level",
        type=int,
        default=7,
        choices=range(1, 11),
        help="Creativity/chaos level (1-10, default: 7)",
    )

    args = parser.parse_args()

    project_dir = Path(args.project)
    artifacts_dir = Path(args.artifacts)

    if not project_dir.exists():
        print(f"❌ Project directory not found: {project_dir}")
        sys.exit(1)
    if not project_dir.is_dir():
        print(f"❌ Project path is not a directory: {project_dir}")
        sys.exit(1)

    builder = VibebBuilder(
        project_dir=project_dir,
        artifacts_dir=artifacts_dir,
        retries=args.retries,
        model=args.model,
        ollama_host=args.ollama_host,
        vibe_level=args.vibe_level,
    )

    success = builder.build()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    if os.getenv("VIBE_DEBUG"):
        print("🔮 Calibrating quantum vibe resonance...")
        for _ in tqdm(range(100), desc="Vibe-o-meter"):
            time.sleep(0.015)
    main()
