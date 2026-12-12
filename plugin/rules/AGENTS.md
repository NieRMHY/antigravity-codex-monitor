# Monitor Dispatch Rules

- **Explicit user trigger only**: Do **not** proactively dispatch tasks to Codex or DSH. Handle tasks directly unless the user explicitly asks to dispatch (e.g., handing off to Codex/DSH or running via Monitor) or asks to open/operate the Monitor panel.
- **Use bundled skill on demand**: Only when the user explicitly requests a Monitor dispatch/action—or when a Monitor event/hook notification arrives—read and follow the bundled `monitor-dispatch` skill for tool arguments, follow-up handling (`event` sidecar vs `timer` schedule), and verification.
- **Core invariants**:
  - Use a fresh `dispatch_id` (with no `resume_session_id`) for each new independent task; reuse the original ID only to recover an unreceived receipt.
  - For executor questions, options, or routine approvals, evaluate and reply directly via `reply_to_monitor_question` within the agreed scope; escalate to the user only for destructive/high-risk actions, genuine requirement trade-offs, or first-dispatch panel executor selection.
  - When a Monitor hook or event sidecar delivers a panel-submitted reply or terminal receipt, follow that child ID / artifact without resubmitting, and read `final_message_file` when `truncated: true`.
