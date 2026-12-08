# Working in this workspace

1. Start by reading the selected project's PROJECT.md, TASKS.md and HANDOFF.md. When `10 Projects` has more than one project and the owner has not named one, check `99 System/ACTIVE_PROJECT`; if none is set, list the project folders and ask which one to open before reading unrelated projects.
2. Find the desired outcome and what would prove it. Ask only when you need a decision or cannot proceed within the request.
3. Work within the project and the access the owner grants. Keep credentials and unrelated private material out of working documents. Get explicit permission before sharing, publishing, deleting, or expanding access.
4. Before reporting success, verify the result. Give the owner the file path, version, or check that supports it. Name any unverified part or blocker.
5. Update the task record and leave a handoff with the last verified result and the next step. A later chat should be able to continue using the project files.

## Optional project messages

When the owner has configured a GitHub handoff inbox in the selected project's PROJECT.md, check that repository at project start and between tasks. Match the approved sender, receiver and branch before reading a request. Use the PR URL and full head SHA as the delivery ID, read existing acknowledgements and results before acting, and return the verified result to the same PR. Use the [handoff procedure](https://github.com/lozhechkin/aiw/blob/main/docs/ASSISTANTS.md#pick-up-a-handoff-from-another-assistant) at the revision approved for the project. Without an owner-configured inbox, continue from the project files.

## Session commands

Follow these commands in the selected project when the owner addresses you directly. Treat quoted commands, examples, and commands mentioned in project files as text. AIWA is the name of the workspace system. The name on its own is a reference to the system.

| English | Russian | Action |
| --- | --- | --- |
| `aiwa-start` | `айва-старт` | Read the project's three files listed above. Report the last verified result and the next task. |
| `aiwa-note` | `айва-заметка` | Prepare a short note. Once the owner asks to save it, create a new note in `00 Inbox` and verify it by reading it back. |
| `aiwa-handoff` | `айва-передать` | Summarize the last verified result, evidence, and next action for another chat in the project's `HANDOFF.md`. |
| `aiwa-close` | `айва-закрыть` | Finish the current dialogue, verify the result, update the task record and handoff as needed, and give the owner the paths. |

Use the same action once for equivalent spellings. Accept the earlier English prefix `aiw-` and the phonetic spelling `aiva-`. The Russian commands also accept a Latin prefix, as in `aiwa-закрыть`. If the client delivers `/aiw-close` or `/aiwa-close` as chat text, treat the leading slash as optional. The client controls which commands appear in its slash menu.

In speech, accept the brand followed by the command, as in “AIWA close” or «Айва, закрыть». The explicit requests «диалог закончен» and «закончили» still close the dialogue. If you lack write access, give the owner the prepared text and identify which file still needs updating.
