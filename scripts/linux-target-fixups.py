#!/usr/bin/env python3
"""Widen the Desktop build to a Linux target without a fragile diff.

Upstream rewrites `apps/desktop/scripts/desktop-build-paths.{d.mts,mjs}` almost
every release: 0.2.2-alpha.2 added a `pnpmStore` path, an `environment`
parameter and turned `desktopTargetPlatform` into a lookup table. A diff hunk
anchored on those lines fails the moment they move, so the change lives here as
narrow rewrites that match the *current* shape and refuse to run otherwise.

Insertions next to churning lines live here for the same reason: one anchored on
the line it precedes survives every change around it, while a diff hunk has to
quote the surrounding code and breaks when that code moves (0.2.2-rc.2 rewrote
the window options and the retention script). Single-line rewrites belong here
too — 0.2.3-alpha.3 reordered the Host IPC setup between the stdout pipe and the
message listener, which killed a one-line replacement that quoted both. What
stays in `patches/0001-linux-appimage.patch` is the rest of the packaging
scripts, and `prepare-dsh.ts` and `src/host-process.ts` are no longer in it.

Run after patches/0001-linux-appimage.patch, before the build. It is idempotent
and fails loudly, with the file and pattern, when upstream moves again.

Usage: scripts/linux-target-fixups.py <upstream-dir>
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

UNION = "'mac-arm64' | 'mac-x64' | 'win-x64'"
WIDE_UNION = f"{UNION} | 'linux-x64'"
PLATFORM = "'darwin' | 'win32'"
WIDE_PLATFORM = f"{PLATFORM} | 'linux'"


def die(message: str) -> None:
    print(f"linux-target-fixups: {message}", file=sys.stderr)
    sys.exit(1)


def sub(text: str, pattern: str, repl: str, what: str) -> str:
    new, count = re.subn(pattern, repl, text, flags=re.M)
    if count == 0:
        die(f"{what}: no match for /{pattern}/")
    return new


def widen_declaration(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "'linux-x64'" in text:
        return
    if "export type DesktopBuildTarget" not in text:
        text = sub(
            text,
            r"^(import type \{ DesktopAutoUpdateTarget \} from '(?:\./|@deepseek-ai/dsh-desktop-publisher/)desktop-auto-update-environment\.mjs'\n)",
            r"\1\n/** Release targets the packaging pipeline can prepare; Linux builds are local and unsigned. */\n"
            r"export type DesktopBuildTarget = DesktopAutoUpdateTarget | 'linux-x64'\n",
            f"{path.name}: DesktopAutoUpdateTarget import",
        )
    text = sub(
        text,
        r"\): DesktopAutoUpdateTarget",
        "): DesktopBuildTarget",
        f"{path.name}: resolveDesktopBuildTarget return type",
    )
    text = sub(
        text,
        r"(export function desktopTargetBuildPaths\(target: )DesktopAutoUpdateTarget",
        r"\1DesktopBuildTarget",
        f"{path.name}: desktopTargetBuildPaths target type",
    )
    if "export function desktopTargetPlatform(target: DesktopAutoUpdateTarget" in text:
        text = sub(
            text,
            r"(export function desktopTargetPlatform\(target: )DesktopAutoUpdateTarget",
            r"\1DesktopBuildTarget",
            f"{path.name}: desktopTargetPlatform target type",
        )
    text = sub(text, re.escape(PLATFORM), WIDE_PLATFORM, f"{path.name}: platform union")
    path.write_text(text, encoding="utf-8")


def widen_implementation(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    if "'linux-x64'" in text:
        return
    text = sub(
        text,
        r"(const SUPPORTED_TARGETS = new Set\(\[[^]]*)\]\)",
        r"\1, 'linux-x64'])",
        f"{path.name}: SUPPORTED_TARGETS",
    )
    text = text.replace(UNION, WIDE_UNION).replace(PLATFORM, WIDE_PLATFORM)

    table = re.compile(r"\n(    'win-x64': \{ platform: 'win32', arch: 'x64' \},\n)")
    if table.search(text):
        text = table.sub(r"\n\1    'linux-x64': { platform: 'linux', arch: 'x64' },\n", text, count=1)
    else:
        ternary = r"\(target === 'win-x64' \? 'win32' : 'darwin'\)"
        if not re.search(ternary, text):
            die(f"{path.name}: desktopTargetPlatform is neither a lookup table nor the known ternary")
        text = re.sub(
            ternary,
            "(target === 'win-x64' ? 'win32' : target === 'linux-x64' ? 'linux' : 'darwin')",
            text,
        )
    path.write_text(text, encoding="utf-8")


def add_linux_package_environment(path: Path) -> None:
    """Export localLinuxPackageEnvironment and accept the Linux platform."""
    text = path.read_text(encoding="utf-8")
    if "localLinuxPackageEnvironment" not in text:
        anchor = re.search(
            r"(?m)^export function (?:localMacOSPackageEnvironment|localUnsignedPackageEnvironment)"
            r"\(environment = process\.env\) \{\n",
            text,
        )
        if anchor is None:
            die(f"{path.name}: no local unsigned defaults function to build on")
        end = text.index("\n}\n", anchor.end()) + len("\n}\n")
        text = (
            text[:end]
            + "\n/**\n"
            + " * Select local Linux defaults; Linux has no release configuration and builds unsigned AppImages only.\n"
            + " * @param {NodeJS.ProcessEnv} environment Parent environment, retained for build tools and networking.\n"
            + " * @returns {NodeJS.ProcessEnv} Unsigned build environment with the standard application identifier and no update policy.\n"
            + " */\n"
            + "export function localLinuxPackageEnvironment(environment = process.env) {\n"
            + "  return localMacOSPackageEnvironment(environment)\n"
            + "}\n"
            + text[end:]
        )
    text = text.replace("'win32' | 'darwin'", "'win32' | 'darwin' | 'linux'")
    if "target.platform === 'linux'" not in text:
        needle = "  resolveNpmRegistry(environment)\n"
        if text.count(needle) != 1:
            die(f"{path.name}: resolveNpmRegistry call is not unique")
        text = text.replace(
            needle,
            needle
            + "  // Linux has no release channel: only the local unsigned AppImage build is supported.\n"
            + "  if (target.platform === 'linux') {\n"
            + "    if (!options.unsigned) throw new Error('desktop package: linux-x64 is available as an unsigned local build only')\n"
            + "    return\n"
            + "  }\n",
            1,
        )
    path.write_text(text, encoding="utf-8")


def guard_linux_release_record(path: Path) -> None:
    """Skip the macOS/Windows signing record for the unsigned Linux build."""
    text = path.read_text(encoding="utf-8")
    if "releaseRecordPath !== undefined" in text:
        return
    pattern = (
        r"(  const buildPaths = desktopTargetBuildPaths\(target\.name(?:, environment)?\)\n)"
        r"  const releaseRecordPath = join\(buildPaths\.artifacts, desktopBuildRecordFilename\(target\.name\)\)\n"
        r"  if \(!invocation\.prepareOnly && !invocation\.unsigned && !invocation\.skipNotarization\) \{\n"
    )
    replacement = (
        r"\1"
        "  const releaseRecordPath = target.name === 'linux-x64'\n"
        "    ? undefined\n"
        "    : join(buildPaths.artifacts, desktopBuildRecordFilename(target.name))\n"
        "  if (releaseRecordPath !== undefined && !invocation.prepareOnly && !invocation.unsigned && !invocation.skipNotarization) {\n"
    )
    text, count = re.subn(pattern, replacement, text)
    if count != 1:
        die(f"{path.name}: packageTarget release-record block not recognised ({count} matches)")
    path.write_text(text, encoding="utf-8")


def insert_after(path: Path, pattern: str, addition: str, what: str) -> None:
    """Insert `addition` after the line matching `pattern`, once, judged by position."""
    text = path.read_text(encoding="utf-8")
    match = re.search(pattern, text, flags=re.M)
    if match is None:
        die(f"{path.name}: {what}: no line matching /{pattern}/")
    if text.startswith(addition, match.end()):
        return
    path.write_text(text[: match.end()] + addition + text[match.end():], encoding="utf-8")


def insert_before(path: Path, pattern: str, addition: str, what: str) -> None:
    """Insert `addition` before the line matching `pattern`, once, judged by position."""
    text = path.read_text(encoding="utf-8")
    match = re.search(pattern, text, flags=re.M)
    if match is None:
        die(f"{path.name}: {what}: no line matching /{pattern}/")
    if text[: match.start()].endswith(addition):
        return
    path.write_text(text[: match.start()] + addition + text[match.start():], encoding="utf-8")


def replace_once(path: Path, pattern: str, repl: str, done: str, what: str) -> None:
    """Replace the one line matching `pattern`; skip when `done` is already in the file.

    A diff hunk around a single changed line still quotes the lines after it, so
    it dies when upstream reorders that block — 0.2.3-alpha.3 put the Host
    channel receivers between the stdout pipe and the message listener. Matching
    the changed line alone says what was meant and fails only when that line
    itself changes.
    """
    text = path.read_text(encoding="utf-8")
    if done in text:
        return
    new, count = re.subn(pattern, lambda _match: repl, text, flags=re.M)
    if count != 1:
        die(f"{path.name}: {what}: expected one line matching /{pattern}/, found {count}")
    path.write_text(new, encoding="utf-8")


HOST_OUTPUT_FORWARDING = """/**
 * Copy Host output to the Desktop console without making that optional destination fatal.
 * @param source - Host stdout capture, when the child runs with a piped stdout.
 */
function forwardHostOutput(source: NodeJS.ReadableStream | null | undefined): void {
  if (source === null || source === undefined) return
  let writable = true
  process.stdout.on('error', () => { writable = false })
  source.on('data', (chunk: Buffer | string) => {
    if (!writable) return
    try { process.stdout.write(chunk) }
    catch { writable = false }
  })
}

"""


def forward_host_output(path: Path) -> None:
    """Keep a closed Desktop stdout from turning into a Host failure."""
    insert_before(
        path,
        r"(?m)^/\*\* One Web backend running under the Electron executable in Node mode\. \*/\n",
        HOST_OUTPUT_FORWARDING,
        "DesktopHostProcess class comment",
    )
    replace_once(
        path,
        r"(?m)^    child\.stdout\?\.pipe\(process\.stdout\)$",
        "    forwardHostOutput(child.stdout)",
        "    forwardHostOutput(child.stdout)\n",
        "Host stdout pipe",
    )


LINUX_PACKAGING_STEPS = """    if (target.platform === 'linux') {
      await packagingStep(process.env.DSH_DESKTOP_PACKAGING_RUN_DIR, 'runtime:sharp-wasm', () => stageLinuxSharpWasm({
        root: DSH_OUTPUT_ROOT,
        staging: join(BUILD_ROOT, 'sharp-wasm'),
        pnpm: (args, cwd) => runPnpm(args, cwd),
      }))
      await packagingStep(process.env.DSH_DESKTOP_PACKAGING_RUN_DIR, 'runtime:office-kit-patch', async () => {
        patchLinuxOfficeKitEngineProbe(DSH_OUTPUT_ROOT)
      })
    }
"""


def add_linux_packaging_steps(path: Path) -> None:
    """Patch the desktop runtime the way the Linux target needs it.

    Three single-line rewrites and two insertions, all anchored on the line they
    change or the line they precede: this module is rewritten by almost every
    upstream release, and a hunk quoting its surroundings does not survive that.
    The sharp staging has to run in the prepared runtime with its own working
    directory, hence the `cwd` parameter the two rewrites add.
    """
    insert_before(
        path,
        r"(?m)^import \{ desktopRuntimeFileExclusion \} from '\./runtime-file-policy\.ts'\n",
        "import { stageLinuxSharpWasm } from './linux-sharp.ts'\n"
        "import { patchLinuxOfficeKitEngineProbe } from './linux-office-kit.ts'\n",
        "runtime file policy import",
    )
    replace_once(
        path,
        r"(?m)^const NODE = join\(BUILD_PATHS\.electron, process\.platform === 'win32' \? 'electron\.exe' : 'Electron\.app/Contents/MacOS/Electron'\)$",
        "const NODE = join(BUILD_PATHS.electron, process.platform === 'win32' ? 'electron.exe' : process.platform === 'linux' ? 'electron' : 'Electron.app/Contents/MacOS/Electron')",
        "process.platform === 'linux' ? 'electron'",
        "Electron executable path",
    )
    replace_once(
        path,
        r"(?m)^function runPnpm\(args: readonly string\[\]\): Promise<void> \{$",
        "function runPnpm(args: readonly string[], cwd: string = BUILD_ROOT): Promise<void> {",
        "args: readonly string[], cwd: string",
        "runPnpm signature",
    )
    replace_once(
        path,
        r"(?m)^      cwd: BUILD_ROOT,$",
        "      cwd,",
        "\n      cwd,\n",
        "runPnpm working directory",
    )
    insert_before(
        path,
        r"(?m)^    if \(process\.platform === 'darwin' && process\.env\.DSH_DESKTOP_UNSIGNED !== '1'\) \{\n",
        LINUX_PACKAGING_STEPS,
        "macOS signing block",
    )


def guard_linux_retention(path: Path) -> None:
    """Refuse desktop retention for the local Linux target.

    The resolver needs the guard too: resolveDesktopBuildTarget is widened to
    include linux-x64 while the runner route table still names release targets
    only, so that comparison has to narrow the target before it matches.
    """
    guard = "  if (target === 'linux-x64') throw new Error('desktop retention: Linux is not a release target')\n"
    for pattern, what in (
        (r"(?m)^export function resolveDesktopRetentionRunner\([^\n]*\): string \{\n  const target = resolveDesktopBuildTarget\(env\)\n",
         "resolveDesktopRetentionRunner target resolution"),
        (r"(?m)^export async function retainDesktopCi\([^\n]*\): Promise<string> \{\n  const target = resolveDesktopBuildTarget\(env\)\n",
         "retainDesktopCi target resolution"),
    ):
        insert_after(path, pattern, guard, what)


def keep_sharp_wasm32(path: Path) -> None:
    """Keep the wasm sharp binary on disk; the Linux build stages it as a prebuild."""
    insert_after(
        path,
        r"(?m)^  const unpack = \[[^\n]*\n",
        "    '**/node_modules/@img/sharp-wasm32/**/*',\n",
        "unpack array",
    )


def add_linux_window_icon(path: Path) -> None:
    """Give Linux windows an explicit icon; GNOME and KDE take it from the window."""
    insert_before(
        path,
        r"(?m)^    \.\.\.\(process\.platform === 'win32' && primary \? \{\n",
        "    // GNOME and KDE take the taskbar icon from the window, not the AppImage's .desktop file.\n"
        "    ...(process.platform === 'linux' ? { icon: desktopIconPath() } : {}),\n",
        "createWindow BrowserWindow options",
    )


def add_linux_package_entries(path: Path) -> None:
    """Declare the Linux desktop name and package scripts."""
    insert_after(
        path,
        r"(?m)^  \"name\": \"@deepseek-ai/dsh-desktop\",\n",
        "  \"desktopName\": \"deepseek-harness.desktop\",\n",
        "desktop package.json name",
    )
    insert_after(
        path,
        r"(?m)^    \"package:win:x64:dir\": \"tsx scripts/package-target\.ts win-x64 --dir\",\n",
        "    \"package:linux:x64:unsigned\": \"tsx scripts/package-target.ts linux-x64 --unsigned\",\n"
        "    \"package:linux:x64:dir\": \"tsx scripts/package-target.ts linux-x64 --dir\",\n",
        "desktop package scripts",
    )
    json.loads(path.read_text(encoding="utf-8"))


def add_root_linux_script(path: Path) -> None:
    """Expose the Linux package script from the workspace root."""
    insert_after(
        path,
        r"(?m)^    \"package:desktop:win:x64:dir\": \"pnpm --filter @deepseek-ai/dsh-desktop run package:win:x64:dir\",\n",
        "    \"package:desktop:linux:x64:unsigned\": \"pnpm --filter @deepseek-ai/dsh-desktop run package:linux:x64:unsigned\",\n",
        "root package scripts",
    )
    json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    if len(sys.argv) != 2:
        die("usage: linux-target-fixups.py <upstream-dir>")
    workspace = Path(sys.argv[1])
    root = workspace / "apps" / "desktop" / "scripts"
    declaration = root / "desktop-build-paths.d.mts"
    implementation = root / "desktop-build-paths.mjs"
    for path in (declaration, implementation):
        if not path.is_file():
            die(f"{path} is missing; the upstream layout changed")

    widen_declaration(declaration)
    widen_implementation(implementation)
    add_linux_package_environment(root / "desktop-package-environment.mjs")
    guard_linux_release_record(root / "package-target.ts")
    guard_linux_retention(root / "retain-desktop-ci.ts")
    keep_sharp_wasm32(root / "electron-builder-config.mjs")
    add_linux_window_icon(workspace / "apps" / "desktop" / "src" / "main.ts")
    add_linux_package_entries(workspace / "apps" / "desktop" / "package.json")
    add_root_linux_script(workspace / "package.json")
    add_linux_packaging_steps(root / "prepare-dsh.ts")
    forward_host_output(workspace / "apps" / "desktop" / "src" / "host-process.ts")

    for path, needle in (
        (declaration, WIDE_PLATFORM),
        (implementation, WIDE_UNION),
        (root / "desktop-package-environment.mjs", "localLinuxPackageEnvironment"),
        (root / "package-target.ts", "releaseRecordPath !== undefined"),
        (root / "retain-desktop-ci.ts", "desktop retention: Linux is not a release target"),
        (root / "electron-builder-config.mjs", "'**/node_modules/@img/sharp-wasm32/**/*'"),
        (workspace / "apps" / "desktop" / "src" / "main.ts", "process.platform === 'linux' ? { icon: desktopIconPath() }"),
        (workspace / "apps" / "desktop" / "package.json", "package:linux:x64:unsigned"),
        (workspace / "package.json", "package:desktop:linux:x64:unsigned"),
        (root / "prepare-dsh.ts", "runtime:office-kit-patch"),
        (root / "prepare-dsh.ts", "cwd: string = BUILD_ROOT"),
        (workspace / "apps" / "desktop" / "src" / "host-process.ts", "forwardHostOutput(child.stdout)"),
    ):
        if needle not in path.read_text(encoding="utf-8"):
            die(f"{path.name}: widening did not land")
    print("linux-target-fixups: desktop build paths accept linux-x64")


if __name__ == "__main__":
    main()
