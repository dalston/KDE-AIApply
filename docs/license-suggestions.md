# Licence suggestions (no licence chosen yet)

No `LICENSE` file is included in this repo. The choice is David's, before
the first public release. Plain-language comparison:

## MIT (recommended for this project)
- Simplest, most permissive, shortest.
- Anyone can use, copy, modify and share the code, including in closed
  products, as long as the licence notice stays attached.
- No patent grant, no conditions beyond keeping the notice.
- Best fit for a personal utility you want others to be able to use freely
  with the least friction.

## Apache-2.0 (alternative if patent protection matters)
- Like MIT, permissive, but adds an explicit patent grant: contributors
  grant patent rights for their contributions, and lose them if they sue
  over the project.
- Slightly longer, requires noting changes made to files.
- Choose this if you want the same openness as MIT plus patent protection.

## GPLv3 (only if you want copyleft)
- Anyone who distributes a modified version must share their source under
  the same licence.
- Strongest protection against the code being taken closed-source, but it
  limits who can reuse it (e.g. in proprietary products) and adds
  compliance work.
- Not recommended for a personal workstation utility unless copyleft is a
  deliberate goal.

## Recommendation
MIT for this project: simplest, permissive, matches a personal utility.
Apache-2.0 if patent protection matters to you. Once David picks one,
add the `LICENSE` file and update `pyproject.toml` (`license` field) and
the README.
