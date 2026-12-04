# AI providers and model selection

**AI 供应商** manages tenant-owned OpenAI-compatible connections. Each record has
a name, API base URL, encrypted API key, enable switch and model directory. Use
the provider's API root, for example `https://models.example.com/v1`, not a full
`/chat/completions` path. Other API dialects are not supported in this release.

## Setup

1. A tenant administrator adds a provider using a connection preset or a custom
   API root, then saves its key. **实际请求地址** shows the resolved directory and
   text-generation endpoints. **测试目录连接** uses the saved configuration to
   check `GET /models` and shows the result and latency without updating the
   catalog.
2. In **模型目录**, use **同步目录** to replace the fetched catalog after a
   successful response. A failed sync keeps the last saved catalog. Use
   **手动添加** to add one or more model IDs or aliases, one per line, and use
   row actions to edit or remove a manual entry. Manual entries survive a
   successful sync. Search by model ID or filter by source or current references.
   **配置引用** shows conversation, vision, drawing, and explicit group model
   selections. The directory also shows referenced model IDs outside the saved
   catalog. Edit the capability or group configuration to change its selection.
3. In **AI 助手**, choose provider/model pairs independently for conversation,
   [vision](ai-vision.md) and [drawing](ai-drawing.md). Listed models are suggested;
   unlisted aliases can also be typed directly. The model field searches the
   selected provider's catalog without opening a long native dropdown. It shows
   at most 12 matches and the total count; refine the search to find more models.
   Click a result or use the arrow keys and Enter to select it. Free-typed IDs are
   preserved when leaving the field, and a listed current model appears first
   when opening unfiltered suggestions. Changing the provider clears the old
   model choice, without changing other capabilities.
4. In a group's **AI 对话** settings, either inherit the tenant conversation
   provider or select a complete provider/model pair. A model-only override uses
   the inherited provider. Vision and drawing use their tenant-level selections,
   with separate group permission switches.

Use a model row's **测试** button or **输入 ID 测试** to send one short text
request to `POST /chat/completions` and see the result, latency, and reported
token usage. Text tests can incur provider charges. Use the vision test in
**AI 助手** to verify vision. Directory access, text generation, vision, and
drawing are separate capabilities.

## Credentials and access

Keys are encrypted at rest and never returned in HTML, model pickers or group
configuration. A blank key retains the existing key only when the API base is
unchanged. Changing the base requires a new key to enable the connection. To
remove a key, disable the provider and use the explicit clear control. Requests
carrying a provider key do not follow redirects.

Only tenant administrators can add, change, test, sync or delete connections; mutations
also require CSRF and an active subscription. All lookups and selections are
tenant-scoped. Stale model refreshes cannot overwrite a changed connection.
Disabled, missing or foreign selections fail closed: no other provider's key is
borrowed. A provider referenced by any capability or group cannot be deleted;
change those selections first. Disabling a shared provider affects all its users.

## Upgrade

Apply the standard Alembic upgrade before starting the application. The migration
copies existing chat and vision ciphertext into separate imported connections,
preserves their model choices, and converts group endpoint/key overrides into
complete connections using their previous effective values. Model-only overrides
remain model-only overrides. Unrelated group settings are retained.

The old capability endpoint/key columns and group secret fields are removed,
not dual-written. Drawing stays off until explicitly configured and enabled.
Old drawing-plugin bindings and credentials are not imported or automatically
authorized. Schema downgrade restores the selected conversation/vision connection
fields; it cannot represent unused extra providers or drawing-attempt history.
Back up the database before migration, and never roll back and replay paid jobs
as though the provider had refunded or cancelled them.
