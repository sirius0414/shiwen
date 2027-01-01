# Configure models on the server

English · [简体中文](models.zh-CN.md)

Shiwen uses local rules when models are disabled. The server makes model calls only for selected operations and authorized data. Collector credentials do not authorize inference.

## Add an API connection in the browser

1. Sign in over HTTPS or loopback and open **Data & Settings** → **Models & costs** → **Add API connection**. Name the connection and choose Responses API or Chat Completions. Enter a trusted provider’s public HTTPS base URL with any required prefix such as `/v1`. Leave out credentials, query strings and operation paths.
2. Enter the API key in its password field. Type the model ID or choose **Load models** to request the list from `/models` at that address. Manual entry works when listing is unavailable. Re-enter the key after changing the URL, protocol or storage option.
3. Choose **Reasoning effort** below the model ID. **Provider default** omits the effort parameter. Tests and extraction use the same setting. Supported levels vary by model. Higher effort can take longer and use more tokens. Select **Reasoning effort** on a saved connection to change it.
4. To enable the extraction default, set the daily request limit and allow provider charges. **Output format and costs** lets you choose the structured output format and specify input and output rates per million tokens. A monetary cap requires both rates. Without rates, only the request and frequency limits apply. Your provider may still charge you.
5. Choose **Save connection**. Saving makes no model requests. Activating a connection turns off background model processing. A change of recipient or key requires fresh source permissions. **Test connection** sends one live generation request without personal material. It checks the JSON answer to a random arithmetic problem and shows usage. This request counts toward the limit and may incur charges.

**Load models** only reads the list. If a test fails, follow the message on the connection to check the model ID, protocol, reasoning effort or output format. Tests never retry automatically. When **Key needed** appears, choose **Re-enter API key** to keep the other settings. Rate limits, model selection by operation and background processing are under **Advanced settings**.

By default the server holds the key in memory for the current login. Enter it again after logout, expiry or restart. On servers with a system credential store, you can opt into encrypted storage across logins. The standard NAS container uses session keys. Portable backups exclude connections and keys. Editing or removing a connection in **Models & costs** preserves usage history.

## Set up the file catalog

Skip this section for browser API connections. For manual deployment, open **Data & Settings** → **Models & costs** → **Advanced settings** → **Export a file for manual setup**. Keep API keys, passwords and tokens out of all fields.

1. Select **Add a model**, choose a service, enter its model ID, operations and actual rates, then select **Add to draft**. Give embeddings a separate route.
2. Select **Review file contents** and check the destination, prices per million tokens and operations.
3. Select **Download models.local.json**. Leaving this settings page clears your draft. Downloading a file does not contact a provider, replace the active catalog or enable models.

Once the file is on the server, check the configuration offline.

```sh
shiwen gateway --config models.local.json --lang en check
```

From a source installation, you can also use `python -m shiwen.gateway` in place of `shiwen gateway`. For a portable package, use the included launcher. The check validates the file format and route constraints without opening the credential store or contacting a provider. Check the provider, rates, permissions and any local model files separately before connecting as described below.

Keep a UTF-8 JSON file named `models.local.json` in a private directory outside the source tree. Give the server's OS account exclusive access. Pass the file to the server with `--model-config models.local.json`. Restart after editing it. Review the selected routes in **Data & Settings** before processing any records.

The example uses an invalid endpoint, placeholder models and illustrative prices. Replace the values with your provider's supported model IDs and rates. Remove unused routes. Never put keys or tokens in this file.

```json
{
  "routes": [
    {
      "id": "editor", "kind": "compatible", "model": "example-writer",
      "base_url": "https://gateway.invalid/v1",
      "operations": ["generate", "verify"],
      "input_micros": 200000, "output_micros": 800000,
      "max_output_tokens": 2048
    },
    {
      "id": "encoder", "kind": "api", "model": "example-vector",
      "operations": ["embed"], "dimensions": 384,
      "input_micros": 50000, "output_micros": 0
    },
    {
      "id": "plan", "kind": "plan", "profile": "default", "model": "example-plan-model",
      "operations": ["generate"]
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `id` | Stable route ID. The UI shows the ID and model. Use non-sensitive labels. |
| `operations` | A text model may generate proposals (`generate`), check them (`verify`), or both. Give each embedding model a separate `embed` route with the expected response `dimensions`. |
| `kind` | `api` uses the OpenAI Platform Responses or Embeddings endpoint. `compatible` uses a configured Chat Completions or Embeddings server. `plan` uses a separate Sign in with ChatGPT session. `local` runs an installed embedding model. |
| `profile` | Optional label for a local ChatGPT registration. The default is `default`. Give separate registrations distinct labels. Labels are visible to signed-in browsers. Keep personal information out of them. |
| `base_url` | Required for `compatible`. Supply an HTTPS API root without a trailing slash, query string or credentials. Plain HTTP requires a literal loopback IP. Redirects and environment proxies are disabled. Check the gateway's own retention, retries, downstream models and charges before enabling it. |
| `auth` | Defaults to `system`. Use `none` for a compatible server without authentication. Local embeddings require `none`. |
| `format` | Keep the default `json_schema` where supported. Use `json_object` only for models limited to JSON mode. This mode can return missing fields or unsupported labels. Shiwen checks both formats locally and rejects invalid responses. The provider may still charge for them. |
| `max_input_bytes`, `max_output_tokens` | The default input limit is 65,536 serialized UTF-8 bytes. API and compatible text routes request up to 2,048 output tokens by default. The plan preview has no request field for an output cap. |
| `input_micros`, `output_micros` | Required for API and compatible routes. Integer microdollars per million tokens. For example, $0.20 per million is `200000`. Specify zero rates only where the service actually has zero charges. |

## Connect or disconnect

Run these commands on the server machine as the same OS user. Select the route ID you configured. The key prompt hides input. Do not pass secrets as command arguments. The system credential store must be available through macOS Keychain, Windows Credential Manager or Linux Secret Service. The encrypted credential file next to the catalog is separate from the library. Keep it private and exclude it from backups, exports and source control. API routes with the same provider kind and API root share one credential within a catalog. Plan routes share a registration only if their profile labels match.

```text
python -m shiwen.gateway --config models.local.json set-key editor
python -m shiwen.gateway --config models.local.json clear-key editor
python -m shiwen.gateway --config models.local.json login plan
python -m shiwen.gateway --config models.local.json models plan
python -m shiwen.gateway --config models.local.json logout plan
```

For [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source), use the browser on the same user-controlled local machine. Review the requested permissions. The CLI lists visible model names and IDs after sign-in. Set the selected model ID in the catalog. The `models` command refreshes the list. For another ChatGPT registration, add a route with a separate profile and sign in using that route ID. Check the profile label before sending data. Sign-out affects every plan route sharing that profile. If you declined plan use, request consent again with `login plan --consent`. After logout, check ChatGPT settings if remote revocation could not be confirmed. This integration provides eligible inference only. It grants no chat history access. Do not copy credentials from another application or route plan tokens through a proxy. Check the [terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) and [preview limits](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).

## Optional offline embeddings

Keyword search works without this extra. Check for a compatible [ONNX Runtime wheel](https://pypi.org/project/onnxruntime/1.32.0/#files) before installation. The lock file selects version 1.32.0, which provides wheels for CPython 3.11–3.14 on macOS 14+ with Apple silicon, Windows x64 and Arm64, and Linux x86-64 and Arm64 with glibc 2.28+.

Install the `local` extra in the server environment using one of these methods.

- From the source directory, run `uv sync --locked --extra local`. Include `--extra local` on later syncs.
- From the directory containing the release wheel, use the server's Python interpreter to run `python -m pip install "./shiwen-0.1.0-py3-none-any.whl[local]"`. Adjust the filename to match your release.

Models are distributed separately. Review the license on the model card. With the server stopped, copy `tokenizer.json` from the root of the selected revision and the indicated ONNX file into the same dedicated local directory. Use regular files and directories. The server checks their SHA-256 digests before loading the CPU model and never downloads model data on its own.

| Model | Model card license | Revision | File from the model's `onnx` folder |
| --- | --- | --- | --- |
| [MiniLM](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2) | Apache-2.0 | `e8f8c211226b894fcb81acc59f3b34ba3efd5f42` | `model_qint8_arm64.onnx` |
| [E5](https://huggingface.co/intfloat/multilingual-e5-small) | MIT | `614241f622f53c4eeff9890bdc4f31cfecc418b3` | `model_qint8_avx512_vnni.onnx` |

For example, add this entry inside `routes`. Relative paths start at the catalog directory. For E5 use `intfloat/multilingual-e5-small` and its own directory. Rebuild embeddings when changing the model. Question indexing and search both use the E5 query prefix. Long inputs use multiple windows, up to 8,192 tokens and 32,768 characters per question, subject to the route’s byte limit. An oversized question is rejected in full.

```json
{
  "id": "offline", "kind": "local", "operations": ["embed"],
  "model": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
  "model_dir": "offline-model", "auth": "none", "dimensions": 384
}
```

Moving a source's authorization start date later clears all embeddings for that source, even for records that remain visible. To regenerate missing embeddings for existing questions, check the selected model, source permissions, background processing and budget, then choose **Rebuild search index**. Rebuilding may use quota or incur charges on remote routes. It skips cancelled calls, calls with uncertain usage and remote calls already completed under the same policy for that revision. Keyword search remains available.

### Restore access to a source

Disabling a source prevents new searches from returning its records. Before showing a semantic result page, when returning to a tab and periodically while it is active, the browser rechecks access with the server. If the page can no longer be verified, its results are hidden. This check uses the identifiers on that page and a session-bound receipt. It does not submit your query again or call a model. The list reflects the original search. Run a new search to include later additions or refresh the ordering.

Re-enabling a large source restores the index in batches. Search results can be incomplete until this finishes. Track progress or resume an interrupted job under **Processing jobs**.

Shiwen uses local rules for the backlog after access is revoked and granted again. It also repairs duplicate copies locally without extending an existing model job to newly visible records. New arrivals use the current permissions and budget. If you only pause and resume on the same day, that day's unprocessed arrivals can continue automatically while the source permissions and model policy remain unchanged. A pause does not authorize another attempt at an earlier model call.

Retrying a cancelled index restoration continues the remaining local work. Deleting a conversation during restoration also lets the remaining local work continue. Neither action carries forward the old index job's permission to request embeddings.

### Use models after restoring a backup

Reauthorizing a source lets new questions follow your current model settings. Imported questions and replies retain separate protection through edits, late arrivals and recognized copies. Rebuilding knowledge uses local rules. Rebuilding the search index can use a configured offline embedding model for these records. To send an imported question to a remote model, open that question, check the preview and approve the operation. Approval covers only that operation.

### Preview and run an extraction trial

1. Save a generation model and daily limits. Allow model access for enabled sources that retain full text and are not paused. Background processing can stay off.
2. Go to **Data & Settings** → **Extraction trial**. Select sources and sample up to 40 groups or choose **Screen all** to check every branch in the selected sources. Preview runs locally without calling a model. Restored records are excluded by default. You can include them for approval with the current batch.
3. Check the recipient, material and cumulative call and cost limits for the entire trial. Approve one batch of up to 40 groups at a time. Processing pauses between batches until you choose **Review and resume**. The initial reading considers questions, replies and later corrections on the same branch. Additional splits, context checks and synthesis can incur charges beyond the initial estimate. Pausing or leaving the trial page stops further requests. Requests already sent may still incur charges.
4. Inspect each proposal alongside its sources and current entries. Check conditions and quotes, then save a rating. Trials and ratings leave your library, wiki and study history unchanged. Trials expire after seven days. Changes to source permissions, model settings or evidence may invalidate results sooner.

For a completed sample, choose **Repeat this sample** to prepare a comparison. Shiwen verifies the original groups, order, permissions and source text locally. If a group is missing or has changed, preparation stops. Confirm the preview separately to make fresh model calls. The most recent results, ratings and token counts replace the older comparison and keep the original expiry. A new extraction protocol allows another comparison of an existing sample. Full trials and unresolved deliveries cannot be repeated. After an upgrade, a timed-out request followed by a successful, confirmed retry does not block comparison. Its original usage remains unknown.

On completion, use **Reading list** to browse core concepts and practical methods. Expand **Reference notes** for narrow details. Search checks all three sections in the selected batch. Open a lesson to read the claims, then open its group for quotations and ratings. Grouping is limited to the same conversation branch. Topic grouping and checks against additional passages count toward the trial limits. Reading saved results makes no model requests.

**Validation history** shows the packet, source units and field involved in a failed check. Unambiguous reference corrections happen locally. An unresolved item can receive one additional model check within the same limits. Long topics may require separate evidence checks before synthesis. Missing context and unresolved changes keep affected claims on hold. Token totals include checks and corrections with confirmed usage.

Web trials use text as saved at ingestion. After confirmation the model receives approved exchanges, relevant context and analysis hints without additional filtering for links, commands or redaction markers. Previously hidden values cannot be recovered. An external API provider can see personal details present in the saved text. Open a group to review **Text as saved** and the packets before sending.

The preview leaves clear one-off tasks, live lookups, project status and acknowledgments in history. Earlier turns needed to understand an explanation are marked **Context only**. The model can still review an exchange that teaches a method, cause or condition. Each turn needs a complete linked reply. A missing premise or correction can put an exchange on hold.

If a session key expires while the trial is still valid and the connection and material are unchanged, choose **Reconnect trial** in **Extraction trial** or **Models & costs**. Check the recipient and limits, enter the key and renew access for the listed sources. Access covers each entire source. Other sources lose model access. Reconnecting keeps progress, ratings and the original expiry without calling the model. Confirm the current batch again when resuming.

If usage is unconfirmed, check your provider's bill. You can confirm a skip for that group, then choose **Review and resume** for the remaining groups. Skipped groups are never resent in this trial. The original attempts and reserved budget remain on record. Token totals include only confirmed usage.

If **Review timed-out request** appears, check the timestamp and stage against your provider’s records. When the provider confirms failure, choose **Resend once and resume** to retry only that step. Both attempts count against the existing limits and may incur charges. The original usage remains unconfirmed. A second timeout cannot be retried.

Removing a trial also clears extraction checkpoints by default. You can retain valid checkpoints for reuse with the same material and configuration. Running again after clearing them may incur new charges.

## Check a request before sending

Open a question and select **Process with a model**. Review the destination, account label, purpose, and number of batches. Use the page controls for long records. Expand a batch to inspect the available fields. The preview runs on the server without calling the model, opening the system credential store, or spending quota.

Extraction shares only the prepared question and evidence excerpts with short references and processing options. A configured reviewer may receive the same excerpts for up to two disputed batches. Search embeddings use question text. Cancel if sensitive details remain. Confirming queues all batches, including any you have not opened. Refresh the preview if the source, grant, purpose, processing language or model policy changes before confirmation. After confirmation, queued extraction, review and any follow-up keep the label language shown in the preview even if you change the interface language.

This preview covers a manual request. If you prefer to inspect each request in advance, keep automatic model processing off.

### Complete omitted questions

If a model omits a question, Shiwen temporarily retains the validated proposals. Open the original question and choose **Process with a model**. Check the retained count, evidence for the missing questions and total number of batches. You can authorize one follow-up. It excludes questions that already have proposals. One missing question may span multiple batches. Each batch and any additional review count as separate requests.

Shiwen saves the combined result after all proposals pass validation. If evidence cannot be isolated, access has changed, or the earlier outcome is unknown, review the original record. Shiwen will not automatically resend the full request.

### Review an interrupted extraction

If a processing job says its previous inputs could not be verified, open the original question and select **Process with a model**. Check every batch and the recipient before choosing **Confirm batches again**. A new extraction may consume quota or incur charges. Shiwen stops automatic processing when it cannot verify a prior approval. If the same request was already billed or its usage is uncertain, check the provider's usage history and review the original evidence manually.

### Compare two entries

1. Open an entry in **Knowledge**, select **Link entries**, and choose another entry from the same source. You can write the link manually. A model comparison requires an enabled generation model, source permission and available budget. Both entries need complete original answers and must be free of manual rewrites.
2. Select **Compare entries**. Check each question, answer, condition and exception, along with the recipient and estimated usage. Previewing makes no model calls. Choose **Allow one comparison** to proceed. Actual charges depend on the provider.
3. Check the suggested connection and when it applies. Choose **Use suggestion**, then edit it or restore your draft. Only **Confirm and save link** creates the link. Entry text, practice and grades stay unchanged.

Suggestions can be reused for up to 7 days. If a suggestion expires or is removed from the cache, **Allow another comparison** sends the inputs again and may incur a new charge. Shiwen will not automatically resend a request with an uncertain outcome. When an entry changes, its old link explanation is hidden until you review the current versions.

### Check whether a reply addresses a question

1. Select a review model, set a usage limit and allow model access for the source. You can leave background processing off. Open a pending or unresolved knowledge entry with complete evidence and no manual rewrite. If a local caution appears, you can inspect the source first.
2. Choose **Check answer fit** and inspect the question, reply, conditions and exceptions along with the recipient and maximum cost for one request. Previewing makes no model call. Only these fields are sent after confirmation. The preview is valid for 15 minutes in the same browser session with unchanged version and access. Cancel and preview again if anything changes.
3. The opinion concerns relevance only. Check factual accuracy separately. The opinion leaves the entry, confirmation, exercises and grades unchanged. The same library prevents another billable dispatch for that version. If disconnected, refresh to check the result and usage. The server does not automatically retry an uncertain delivery.

The server caches only the judgment and time for that version. Restoring a backup to a new library omits this cache and the usage ledger. A new request requires fresh access and confirmation.

### Get optional feedback on a practice answer

1. Type your own response before revealing the answer. You can always review the reference and assess yourself without a model. To use **Model feedback**, select a generation model and authorize the source. Background processing can stay off.
2. Select **Preview and view hints**. A successful preview shows reference passages and records a hint, even if you cancel. It makes no model call and does not record a grade. Check the exercise, your answer, the evidence for this version, the destination and the estimated usage. Remove sensitive details before continuing. Requests with detected private fields or incomplete evidence are blocked.
3. Check the permission box and select **Confirm and send once** only if you want to share these passages. The preview is valid in this browser session for 15 minutes. Changes to the text, permissions, version or model settings can require a new preview. Each exercise supports one delivered request. If the outcome is uncertain, check your provider’s usage and continue with self-assessment.

Feedback compares cited passages and may identify missing conditions, possible disagreements or points that remain unclear. If you disagree, select **Check sources or correct the reference answer**. Only your explicit self-assessment changes your grade. Shiwen does not save your typed response or model feedback to the library. It retains the hint event and usage accounting. The recipient’s own retention policy applies to data you send.

## Enable calls and check usage

1. Select and save the routes for the operations you want, then authorize each source. Leave unused operations disabled. Choose background execution separately. When you first enable remote inference, add a new recipient, switch accounts, replace credentials, or move from offline to remote inference, Shiwen turns off existing source permissions for model use and clears the associated vectors. Review each source before enabling model use again. This also applies after temporarily disabling a route. Changing only the model ID for an unchanged recipient preserves permissions.
2. Set a daily allowance and a rolling 60-second limit on inference attempts. Connection failures and requests rejected before inference count toward the minute limit only. Generation, verification, and embeddings share these limits across recipients and restarts. Plan sign-in, token refresh, and model catalog checks are separate protocol requests that do not count as inference. Set daily calls to zero to stop inference, even after an administrator removes a selected route or key.
3. Allow metered use separately and set its daily cost limit. The day changes at midnight in Beijing. The service reserves estimated costs before sending, then uses reported token counts when available. Uncertain usage retains the reservation. These estimates depend on the configured prices and provider behavior.
4. A ChatGPT plan may draw on enabled credits. Review [Manage usage](https://chatgpt.com/settings/usage) before enabling it. The local monetary budget applies to priced API routes. It cannot cap credits used by a plan.
5. Review failed calls before retrying. The gateway blocks replays with uncertain outcomes and never switches to a different billing path. Turning off a route prevents future sends. It cannot recall material already delivered to a provider. Review [Platform data controls](https://developers.openai.com/api/docs/guides/your-data) and any compatible gateway's data policy.
