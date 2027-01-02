---
name: llmorch-setup
description: Install the llmorch tools and set them up in this repository (the precheck, the pre-land check and the review skill), or remove them. Use when asked to install, set up or uninstall llmorch.
---

# llmorch setup

Run every command from the repository's root, in the foreground.

1. If `llmorch-plugin --help` fails, install the tools from the git URL with the first of these that is on PATH:

   ```sh
   pipx install "git+https://github.com/erickramer42/LLMOrc"
   uv tool install "git+https://github.com/erickramer42/LLMOrc"
   ```

2. Show what setup would write, and write nothing:

   ```sh
   llmorch-plugin setup . --dry-run
   ```

   Report its `planned` files, the detected `language`, `test` and `trunk`, and the `off` list: each part
   setup leaves off (the dispatcher, services, local models and anything that pushes) with the command that
   turns it on. Turn none of them on unless the user asks for that part by name.

3. Only after the user agrees to the listed files, write them:

   ```sh
   llmorch-plugin setup . --yes
   ```

   When the detected test command is wrong, pass the right one with `--test-command "<command line>"`.

4. Run the precheck with the project name setup printed:

   ```sh
   llmorch-tools precheck --project <name> --repo .
   ```

To remove it, run `llmorch-plugin setup . --uninstall --dry-run`, show the list, and after the user agrees
run `llmorch-plugin setup . --uninstall --yes`. A file changed since setup wrote it is kept and named.
