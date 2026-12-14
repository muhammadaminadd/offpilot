# Security policy

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting
(**Security → Report a vulnerability** on https://github.com/muhammadaminadd/offpilot). You will get an
answer within 7 days.

## Threat model

offpilot lets a language model act on your files and run shell commands. Its protections:

- File tools are confined to the project folder (resolved paths, symlinks included) and cannot write
  inside `.git`.
- Writes and shell commands need your approval unless you choose `auto-edit` (writes only) or `yolo`.
  `plan` mode refuses both.
- `allow_commands` prefix rules (`"pytest*"`) never match commands containing `; & | < > $ \` ( )`
  or newlines, so an allowed prefix cannot be chained into something else.
- The only network connection offpilot makes is to the configured model endpoint. It warns when that
  endpoint is not on your machine.

What it does **not** protect against:

- An approved shell command runs with your user's permissions and is not sandboxed. Read commands
  before approving them, and use `yolo` only in a disposable environment (container, VM, fresh clone).
- Prompt injection: text inside files the model reads (or command output) can try to steer it.
  Approval prompts are the defence; keep them on for untrusted code.
