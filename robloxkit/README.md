# RobloxKit

Two things I reach for on every Roblox project: a clean starting layout and a fast
sanity check before playtesting.

## Scaffold

```powershell
python robloxkit.py new MyGame --dir C:\Projects\Projects
cd C:\Projects\Projects\MyGame
rojo serve
```

Creates:

```
MyGame/
  default.project.json   # ReplicatedStorage.Shared, ServerScriptService.Server,
                         # StarterPlayerScripts.Client
  src/shared/Config.luau
  src/server/init.server.luau
  src/client/init.client.luau
  selene.toml
  stylua.toml
  .gitignore
  README.md
```

The generated code is `--!strict`, uses `task.wait`/`GetService`, and passes its own
linter.

If the destination already contains files, use `--force` to see a preview of every
scaffold file that would be created, kept, or replaced. Existing generated files are
replaced only after an interactive `y` confirmation or the explicit `--yes` opt-in.
For noninteractive use, pass both `--force --yes` to approve the listed replacements.
Files outside RobloxKit's scaffold list are left untouched. Use
`python robloxkit.py new --help` for the full examples and conflict behavior.

## Lint

```powershell
python robloxkit.py lint .\MyGame
python robloxkit.py lint .\MyGame --json
python robloxkit.py stats .\MyGame
```

| Code | Check |
|---|---|
| RK001 | `wait()` instead of `task.wait()` |
| RK002 | `spawn()` instead of `task.spawn()` |
| RK003 | `delay()` instead of `task.delay()` |
| RK004 | `print()` left in code |
| RK005 | `TODO` / `FIXME` |
| RK006 | direct `game.Service` access instead of `GetService` |

Exit code is `1` when issues are found, so it can gate a pre-commit hook or CI step.
`lint --json` prints a stable JSON array only, including `[]` when there are no Lua
files; unreadable scripts appear as `RK000` findings.

## Notes

- The linter is intentionally a fast heuristic, not a full Luau parser or type checker. It strips
  `--` comments before checking code rules so commented-out code doesn't spam results.
- RK004 is a warning by design; remove prints or route them through a logger.
