# Runbook

Every operation is a `make` target. A target that calls AWS requires `ENV=<name>` on the
command line. Settings come from the command line or from `local.mk`, never from the shell
environment.

## Targets

| Target | Purpose | Calls AWS |
|---|---|---|
| `help` | List the targets; with `ENV=<env>`, show each setting and its source | No |
| `setup` | Check Docker, build the runner image, install the locked dependencies | No |
| `runner` | Build the tool runner image (`FORCE=1`: rebuild without cache) | No |
| `shell` | Shell in the runner image (`CMD='...'`: 1 command) | No |
| `hooks` | Enable the git hooks of `.githooks` | No |
| `check` | Linters, format check, unit tests, page build | No |
| `lint` | Linters for workflows, Dockerfiles and shell scripts | No |
| `leaks` | Secret scan of every commit | No |
| `audit` | Vulnerability scan of the locked Python and npm dependencies | No |
| `synth` | Synthesize the stack into `infra/cdk.out` | No |
| `bootstrap` | Create or update this project's CDK bootstrap | Yes |
| `unbootstrap` | Delete this project's CDK bootstrap | Yes |
| `diff` | Show the changes `deploy` would make | Yes, read-only |
| `deploy` | Deploy the environment and upload the page | Yes |
| `status` | Show the state of the environment's stacks and of the bootstrap | Yes, read-only |
| `destroy` | Delete the environment | Yes |
| `github` | Store the GitHub OAuth App's client secret; print the redirect URI | Yes |
| `user` | Create a user or reset a user's password | Yes |
| `login` | Sign a user in through the browser and save the tokens | Yes |
| `chat` | Interactive conversation as a user | Yes |
| `ask` | 1 question as a user | Yes |
| `memory` | Show the stored messages and long-term records of a user | Yes |
| `smoke` | 19 end-to-end checks of the deployed environment | Yes |
| `seed` | Store scripted conversations in a user's memory | Yes |
| `eval` | Ask the cases of `scripts/evals.toml` and record the answers | Yes |
| `compare` | Compare 2 results of `eval` | No |
| `web` | Development server of the page | With `ENV` |
| `web-sync` | Build and upload the page without a stack update | Yes |

## Prerequisites

1. Install Docker, GNU make and the AWS CLI v2 on the host. The targets `login`, `chat`,
   `ask`, `memory`, `smoke`, `seed`, `eval` and `compare` run on the host and require `uv`.
   `eval` also requires `git`. Every other target runs in the tool runner image.
2. Copy `local.mk.example` to `local.mk` and set `PROFILE`, `REGION` and `ACCOUNT_<env>`.
   `local.mk` is not committed.
3. Add `LOGIN_SUFFIX_<env>` to `local.mk`. Generate the value once per environment with
   `openssl rand -hex 4`. The value is the last part of the Cognito login domain
   (`ta-<env>-<suffix>`), which must be unique across AWS.
4. Run `make runner`, then `make hooks`.
5. Sign in: `aws sso login --profile <profile>`.

Every target that calls AWS first compares the account of `PROFILE` with `ACCOUNT_<env>`
and stops when the 2 accounts differ.

## Bootstrap

Run once per account and Region, and again after a change of
`infra/bootstrap/execution-policies.yaml`:

```
make bootstrap ENV=dev
make status ENV=dev
```

Expected in `make status`: `TeamAssistantToolkit CREATE_COMPLETE` and
`team-assistant-cdk-policies CREATE_COMPLETE`.

## GitHub OAuth App

Create 1 OAuth App per environment:

1. Open https://github.com/settings/applications/new.
2. Set the application name to `team-assistant-<env>` and the homepage URL to
   `http://localhost`. Enter any placeholder as the redirect URI. Leave "Allow wildcard
   matching" off. Turn "Expire user access tokens" on.
3. Add the client id to `local.mk`: `GITHUB_CLIENT_ID_<env> = <client id>`.
4. Generate a client secret and keep the secret for `make github`. GitHub shows the secret
   once.

## Deployment

```
make arm64
make diff ENV=dev
make deploy ENV=dev
make github ENV=dev
```

- `make arm64` registers arm64 emulation. The target is required once per boot on an
  x86-64 host, because the agent image is built for linux/arm64.
- `make deploy` performs these steps in order:
  1. Creates the stack `team-assistant-<env>-boundary`.
  2. Deploys the stack `TeamAssistant-<env>`. CDK builds the agent image, pushes the image to
     the bootstrap's image repository, lists IAM changes and asks for confirmation.
  3. Creates and deletes 2 access rules of the Memory gateway (docs/adr/0008).
  4. Registers the GitHub return URLs on the Runtime's workload identity.
  5. Builds the page, writes `config.json` (gateway URL, login domain, login client id,
     audience, environment name) from the stack outputs and uploads the page.
  6. Prints the page's address (stack output `WebUrl`).
- `make deploy` and `make diff` stop when `GITHUB_CLIENT_ID_<env>` is not set.
- `make github` asks for the OAuth App's client secret at a hidden prompt, stores the secret
  and prints a redirect URI. Set that URI as the redirect URI of the OAuth App. The URI
  changes with every new deployment of an environment.

## Users and sessions

```
make user ENV=dev USER=alice
make login ENV=dev USER=alice
make chat ENV=dev USER=alice
```

- `make user` asks for a password 2 times. An empty answer generates a random password,
  which is shown once. Cognito sends no message to the user.
- `make login` opens Cognito's managed login page and saves the tokens. A saved login is
  valid for 1 day.
- `make chat` prints the session id and reads messages from the terminal.
  `SESSION=<id>` continues an earlier conversation.
- `make ask ENV=dev USER=alice PROMPT='...'` sends 1 message and prints the answer.
  `SESSION=<id>` is optional.

To sign in a second user in the same browser, run `make login ENV=dev USER=bob PRINT=1`
and open the printed address in a private window. Close every other private window first, because all
private windows of a browser share their cookies.

## GitHub consent

A user consents once per deployment:

```
make chat ENV=dev USER=alice
alice> List open issues in aws/bedrock-agentcore-sdk-python
```

1. `make chat` prints a consent address.
2. Open the address in a browser that is signed in to GitHub and authorize the app.
3. The browser shows "Consent received". The terminal shows
   `[consent recorded; waiting for the answer]`, followed by the answer.

`make smoke` requires that alice has consented and that bob has not.

## Verification

```
make smoke ENV=dev
make memory ENV=dev USER=alice SESSION=<id>
make seed ENV=dev USER=carol
make eval ENV=dev USER=carol LABEL=first
make compare A=<result> B=<result>
```

`make smoke`:

- Requires saved logins of alice and bob.
- Prints 19 lines, each `PASS` or `FAIL` with the name of the check and a reason.
- Each check of long-term memory waits up to 300 s for a record.
- Creates long-term records for alice and bob. Every word that `make smoke` stores starts
  with `smk`. At the start and at the end of a run, `make smoke` deletes the records that
  hold a word starting with `smk`.

`make seed`:

- Runs the conversations of `scripts/seed.toml` as 1 user, each in its own session.
- Waits until the number of the user's fact and summary records stops changing, for at most
  15 minutes.
- Writes the conversations and every long-term record of the user to
  `measurements/<date>-<env>-<user>-seed.json`. `measurements/` is not committed.
- Use a user that `make smoke` does not use. The records remain until `make destroy`.

`make eval`:

- Asks the user every case of `scripts/evals.toml`, each in a new session. `RUNS=<n>` asks
  each case n times.
- Applies 4 checks to every answer: an answer exists; the answer holds the expected words;
  the model called the expected tool; the judge accepts the answer. The judge is the
  agent's model, called with the operator's profile. The judge compares the answer with the
  `expected` answer of the case. A case without `expected` is not judged.
- Writes `measurements/<date>-<time>-<env>-<LABEL>.json`: the commit, the settings, and for
  every case and run the answer, the tool calls with arguments and results, the token
  counts, the duration and the check results.
- Stores the sessions of the run in the user's memory. The stored sessions change the
  user's long-term records. Before a run whose result will be compared with another
  result, seed a new user.

A reviewer's verdicts are stored beside a result, in `<result>-verdicts.json`:
`{"<case id>#<run>": {"verdict": "right" | "wrong" | "incomplete", "note": "..."}}`.

`make compare` prints the 2 results side by side, 1 row per case. A row shows, for each
result: the runs that passed the 3 checks without a model, the runs the judge accepted, the
runs a reviewer marked right, the tool calls and the input tokens per run. Above the rows,
`make compare` lists the settings that differ between the 2 results.

## Web page

```
make web MOCK=1
make web ENV=dev
make web-sync ENV=dev
```

- `make web MOCK=1` serves the page on http://localhost:5173 with a mock agent and calls no
  AWS service.
- `make web ENV=dev` serves the page on http://localhost:5173 against the deployed agent.
  The target writes `web/public/config.json` from the stack outputs. The file is not committed.
- `make web-sync` builds and uploads the page without a stack update.

Users of the page are created with `make user`. The page has no registration.

## Redeployment

`make deploy` after `make destroy` creates a new user pool, Memory, guardrail, Runtime,
gateways and GitHub provider. Users, conversations, GitHub consents and saved logins of the
earlier deployment are no longer valid. After a deployment that follows `make destroy`:

1. Run `make github` and set the printed redirect URI in the OAuth App.
2. Create the users again (`make user`) and sign the users in again (`make login`).
3. Repeat the GitHub consent for alice.

## Teardown

```
make destroy ENV=dev
make status ENV=dev
```

`make destroy` asks for the stack name and then performs these steps in order:

1. Deletes both secrets of the environment without a recovery window.
2. Empties the page's bucket.
3. Deletes an access rule left by an interrupted `make deploy`.
4. Deletes the stack `TeamAssistant-<env>`, including users and conversations.
5. Deletes the agent images in the bootstrap's image repository, unless another
   environment of the account is still deployed.
6. Deletes the Runtime's log groups.
7. Deletes the stack `team-assistant-<env>-boundary`.

Expected in `make status`: both stacks "does not exist". `make status` also lists what
remains after an environment:

- The CDK bootstrap (`TeamAssistantToolkit`, `team-assistant-cdk-policies`).
- The AgentCore token vault and the GitHub OAuth App.
- CloudWatch metrics (expire after 15 months) and CloudTrail event history (expires after
  90 days).

To delete the CDK bootstrap after the last environment of the account and Region:

```
make unbootstrap ENV=dev
```

`ENV` selects the account to check (`ACCOUNT_dev`). The target refuses while a
`TeamAssistant-*` stack exists. The target asks for the name `TeamAssistantToolkit` and
then performs these steps in order:

1. Deletes the remaining agent images.
2. Deletes the stack `TeamAssistantToolkit`.
3. Deletes every version of every object in the assets bucket, then the bucket.
4. Deletes the stack `team-assistant-cdk-policies`.

Other CDK bootstraps of the account are not changed.

## Troubleshooting

### Settings and sign-in

| Message or symptom | Cause | Action |
|---|---|---|
| `could not read the identity of profile ...` | The AWS sign-in expired | `aws sso login --profile <profile>` |
| `profile ... is not in the account set as ACCOUNT_<env>` | `PROFILE` and `ACCOUNT_<env>` in `local.mk` name different accounts | Correct `local.mk`. Nothing was changed. |
| `GITHUB_CLIENT_ID_<env> is not set` | The OAuth App's client id is missing in `local.mk` | Add `GITHUB_CLIENT_ID_<env>` |
| `LOGIN_SUFFIX_<env> is not set` | The login suffix is missing in `local.mk` | Add `LOGIN_SUFFIX_<env>` (Prerequisites, step 3) |
| Deployment fails because the login domain is taken | Another AWS account uses the same domain prefix | Generate a new `LOGIN_SUFFIX_<env>` |
| `... is not logged in`, or `the saved login ... is for an earlier deployment` | No saved login, an expired login, or a login of an earlier deployment | Run the `make login` command named in the message |
| `make login` signs the first user in again, or `the browser logged in as another user` | The browser holds the cookie of another user's sign-in | `make login ... PRINT=1` in a new private window, with every other private window closed |
| `make login` shows "Login pages unavailable" | The login client has no managed login style | `make deploy ENV=<env>` |

### Deployment and teardown

| Message or symptom | Cause | Action |
|---|---|---|
| `AccessDenied` in a stack event of `make deploy` | The execution policies do not cover the resource type or action | Add a scoped statement to `infra/bootstrap/execution-policies.yaml`, then `make bootstrap ENV=<env>` and `make deploy ENV=<env>` |
| `WARNING ExplicitAuthFlows.1: 'ALLOW_TOKEN_EXCHANGE_IMPERSONATION' is not one of [...]` | The validation in CDK does not know the value. Cognito accepts the value. | None |
| Image build fails with `exec format error`, or stops at the first `RUN` | arm64 emulation is not registered since the last boot | `make arm64` |
| `make destroy` ends with `DELETE_FAILED` | The stack event names the cause | Correct the cause, then `make destroy ENV=<env>` again. The target continues with the remaining steps. |

### Requests

| Message or symptom | Cause | Action |
|---|---|---|
| `not authorised (HTTP 401)` | The gateway or the Runtime rejects the token | `make login`. If the message remains, `make deploy ENV=<env>`. |
| `Transaction token required` | The request reached the Runtime without the gateway in its identity chain: the gateway target did not exchange the token | `make deploy ENV=<env>` |
| `not authorised (HTTP 403): Access denied.` | The session id belongs to another user. The Runtime binds a session id to the user who created the session, also after the session is stopped. | Start a new conversation |
| `the message was refused` | The guardrail flagged the message. Nothing was stored and the model was not called. | Rephrase the message |
| `the message could not be checked` | The guardrail call failed. Nothing was stored and the model was not called. | Read the log line `"event": "guardrail"` with `"tool": "message"`. The line names the error type. |
| The answer says a GitHub result was withheld or could not be checked | The guardrail flagged the tool result, or the guardrail call failed | Read the log line `"event": "guardrail"`. The line names the tool and either `intervened` or the error type. For `AccessDeniedException`: `make bootstrap`, then `make deploy`. |
| 1 message ends with "the conversation could not be read from memory" | The agent could not read the stored conversation after 3 reads. Nothing was answered or stored. | Send the message again. The log line has `"error_type": "history_unavailable"` and the type of the last error as `cause`. |
| Every message ends with "the conversation could not be read from memory", and the log has `Failed to list events` | The Memory gateway evaluates the history read without an actor id (docs/adr/0008). Step 3 of `make deploy` was interrupted, or an access rule for `ListEvents` or `ListSessions` was created manually. | `make deploy ENV=<env>` |
| The answer ignores a stored preference, fact or conversation | The preference listing or a memory tool failed, or the model did not call a memory tool | Read the log for `"event": "preferences_failed"`, `"event": "tool_failed"` (each names the error type) or `"event": "records_not_found"`. `make memory` shows the stored records. `make eval` records every tool call. |
| The page shows "Conversations unavailable" | The agent could not read Memory. The text names the error code. | Read the Runtime's log for the request; `make memory` shows the stored records |

### GitHub

| Message or symptom | Cause | Action |
|---|---|---|
| "The redirect_uri is not associated with this application" | The OAuth App holds the redirect URI of an earlier deployment | Set the URI that `make github` prints |
| `the return carried no state or a different state; consent not forwarded` | The browser returned from another consent attempt, or from a request that is not a consent return | Ask again and open the new consent address |
| `the return carried no session_id` | The return holds no consent session | Ask again and open the new consent address |
| `consent failed: ...` | AgentCore Identity rejected the consent. The text names the error code. | Read the log line with `"outcome": "consent_failed"` |
| GitHub shows no approval screen | The GitHub account approved the OAuth App earlier | None. To see the screen: revoke the app in GitHub (Settings, Applications, Authorized OAuth Apps). |

### Smoke checks

| Message or symptom | Cause | Action |
|---|---|---|
| `github tool` reports that alice has not consented | Missing GitHub consent | Section "GitHub consent" |
| A word check fails with an answer that names another word | The model followed a long-term record of an earlier run | `make smoke` again. Delete a record without the `smk` marker with `aws bedrock-agentcore delete-memory-record`. |
| `new session`: `no record with the word after 300 s ...` | Memory created no preference record within the wait | `make smoke` again; `make memory` shows the stored records |
| `new session`: `a new session's answer lacks the word ...` | The preference record exists and the answer does not follow the preference | Read the answer quoted in the message |
| `direct call`, `agent only` or `memory gateway`: `the pool refused the exchange ...`, or `AccessDeniedException` for `GetSecretValue` | The 3 checks exchange a user's token. The checks read the exchange client's secret (`team-assistant/<env>/exchange`) with the operator's profile. | Grant the operator's profile read access to the secret |
