# Experiments (archived)

Probes and dead ends from getting AoM: Retold running, kept for the record.
They were written to run next to each other in the old flat layout and
reference paths that have since moved, so they won't run unchanged.

| File | What it tested | Outcome |
|---|---|---|
| `fault_probe.c` | What gVisor puts in signal frames | Trap number and error code are 0 → `trapfix` part 1 |
| `seccomp_probe.c` | Can seccomp stand in for syscall user dispatch? | Yes → `trapfix` part 2 |
| `gvisor_aom_test.sh` | Game under plain Wine 11.22 on gVisor | Past the raw-syscall crash; stops at the deliberate illegal instruction |
| `vm_ab.py`, `vm_plainwine_test.sh` | Same under a real kernel (VM sandbox) | Same stop → it's the Wine build, not gVisor |
| `gvisor_proton_test.sh` | GE-Proton's Wine on gVisor | Gets past it; exits after ~15 s without Steam |
| `steam_win.sh`, `steam_gvisor.sh`, `steam_proton.sh` | Windows Steam under Wine / GE Wine | steamwebhelper recursion crash under GE Wine; abandoned |
| `linux_steam_proton_setup.sh` | First wiring of the 64-bit Linux client | Replaced by `guest/game_setup.sh` + `guest/prepare.sh` |
| `gpu_selkies_steam.py`, `sbx_exec.py` | The original launcher and exec helper | Replaced by `cli.py` / `sandbox.py` |
