# Add-ons chart: the /llm budget bot, LiteLLM, Mattermost

`charts/ai-platform-addons` is one Helm chart for the add-ons around the dashboard. Its defaults are the production shape:
only the `/llm` budget bot, talking to a LiteLLM and a Mattermost you already run. `values-sandbox.yaml` turns on
LiteLLM, Mattermost, the traffic simulator, the teams and the lifecycle simulator, as `examples/` runs them.

The bot answers `/llm` in Mattermost with the user's LiteLLM tokens, spend and budget left; `/llm <question>` is answered
by `bot.chatModel` from that data. The Mattermost username must be the LiteLLM user ID.

## Bot on an existing LiteLLM and Mattermost

1. **LiteLLM key.** A read-only `proxy_admin_viewer` user; its key is the bot's `litellm-key`. In the LiteLLM UI:
   Internal Users → Add user, role "Admin Viewer", then create a key for it. Or with the API (the master key in `$MK`):

   ```bash
   curl -s https://litellm.internal/user/new -H "Authorization: Bearer $MK" -H 'Content-Type: application/json' \
     -d '{"user_id": "llm-budget-bot", "user_role": "proxy_admin_viewer"}' | jq -r .key
   ```

   For `/llm <question>` also make a normal key with a small budget (`/key/generate` with `max_budget`): the `chat-key`.

2. **Slash command.** System Console → Integrations → Integration Management: enable custom slash commands. Then in
   the team: Integrations → Slash Commands → Add: trigger word `llm`, request URL
   `http://llm-budget-bot.llm-budget-bot.svc:8080/` (Mattermost in the same cluster) or `https://<bot.expose.host>/`,
   method POST, autocomplete on. Copy the token it shows. Or with mmctl:

   ```bash
   mmctl command create <team> --title "LLM budget" --trigger-word llm --url http://llm-budget-bot.llm-budget-bot.svc:8080/ \
     --creator <admin user> --response-username llm-budget --autocomplete --post
   ```

   Mattermost refuses internal addresses: add `llm-budget-bot.llm-budget-bot.svc` to System Console → Environment →
   Developer → Allow untrusted internal connections (`ServiceSettings.AllowedUntrustedInternalConnections`).

3. **Secret.** Create it before the install; the chart never generates it (keys are never printed or templated):

   ```bash
   oc create namespace llm-budget-bot
   ```

   ```bash
   oc -n llm-budget-bot create secret generic llm-budget-bot --from-literal=litellm-key=<viewer key> \
     --from-literal=slash-token=<slash command token> --from-literal=chat-key=<chat key, optional>
   ```

   Several Mattermost teams: one slash command each, tokens comma-separated in `slash-token`.

4. **Image.** The bot runs `registry.access.redhat.com/ubi9/python-312` (pinned in `charts/ai-platform-addons/images.txt`).
   It goes into the closed network with the dashboard images when you set `ADDONS=bot`:

   ```bash
   ADDONS=bot tools/images.sh save ./images
   ```

   ```bash
   ADDONS=bot tools/images.sh load ./images REGISTRY
   ```

   `ADDONS=1` carries every add-on image (LiteLLM, Mattermost, Postgres too).

5. **Install.** The namespace already exists from step 3, so `bot.namespace.create=false`:

   ```bash
   helm install aid-addons charts/ai-platform-addons -n llm-budget-bot \
     --set bot.namespace.create=false --set bot.litellmUrl=https://litellm.internal \
     --set global.imageRegistry=REGISTRY --set bot.chatModel=<model, optional>
   ```

   LiteLLM behind an internal CA: put the whole trust bundle in a ConfigMap and set
   `--set bot.caBundle.configMap=<name>` (key `ca-bundle.crt`, `bot.caBundle.key` to change). On OpenShift an empty
   ConfigMap labelled `config.openshift.io/inject-trusted-cabundle=true` is filled with the cluster's trusted CAs.
   Mattermost outside the cluster: `--set bot.expose.enabled=true --set bot.expose.host=<host>` gives a Route (OpenShift)
   or an Ingress (Kubernetes), and the slash command URL is `https://<host>/`.

6. **Test.** `/llm` in Mattermost as a user whose username is a LiteLLM user. Bot logs:

   ```bash
   oc -n llm-budget-bot logs deploy/llm-budget-bot
   ```

## Sandbox: everything in one cluster

```bash
helm install aid-addons charts/ai-platform-addons -n default -f charts/ai-platform-addons/values-sandbox.yaml
```

The bot then sits in namespace `mattermost` and calls the in-chart LiteLLM. The teams need Kueue. Then the runtime
steps, which stay out of the chart (they are data, not objects):

- **LiteLLM.** UI on the `litellm` Route, user `admin`, password = the master key
  (`oc -n litellm extract secret/litellm --keys=master-key --to=-`, shown only on your terminal). Make the bot's
  viewer key and the users and keys as in step 1, and the sim's keys: Secret `litellm-sim-keys` in `llm-sim`, key
  `keys.json` = `{"sim-alice-chat": "sk-...", ...}`, one key per alias in `examples/llm-sim/sim.py`.
- **Mattermost.** Set `mattermost.siteUrl` (or `mattermost.host`) to the Route's https URL. Admin commands without a login:

  ```bash
  oc -n mattermost exec deploy/mattermost -- mmctl --local team create --name ai --display-name "AI platform"
  ```

  ```bash
  oc -n mattermost exec deploy/mattermost -- mmctl --local user create --username alice --email alice@example.com --password <password>
  ```

  ```bash
  oc -n mattermost exec deploy/mattermost -- mmctl --local team users add ai alice
  ```

  The slash command as in step 2 (URL `http://llm-budget-bot.mattermost.svc:8080/`, already allowed by the chart),
  then the Secret `llm-budget-bot` in `mattermost`. For the sim's chat: Secret `mattermost-sim-users` in `llm-sim`,
  key `users.json` = `{"alice": "<password>", ...}`.
- **Mattermost Enterprise.** The chart runs Team Edition. For Enterprise from a tar, load the image into the internal
  registry with `examples/mattermost/load-image.yaml`, then set it by digest:

  ```bash
  helm upgrade aid-addons charts/ai-platform-addons --reuse-values --set images.mattermost.repository=image-registry.openshift-image-registry.svc:5000/mattermost/mattermost-enterprise --set images.mattermost.tag=11.1 --set images.mattermost.digest=sha256:<digest>
  ```

  A Mattermost database never goes back to an older version: going from a newer Team Edition to an older
  Enterprise needs a new database (`examples/mattermost/mattermost-enterprise.yaml` shows how, keeping the old one).
  The license lives in the database. Keep the file in Secret `mattermost-license` (key `license`) and upload it
  through stdin, so it is never copied into the pod:

  ```bash
  oc -n mattermost create secret generic mattermost-license --from-file=license=<file>.mattermost-license
  ```

  ```bash
  oc -n mattermost extract secret/mattermost-license --keys=license --to=- | oc -n mattermost exec -i deploy/mattermost -- mmctl --local license upload /dev/stdin
  ```

## Secrets, upgrades and Argo CD

- LiteLLM (`master-key`, `db-password`) and Mattermost (`db-password`) Secrets are generated on the first
  `helm install` and kept on upgrade: the chart reads them back with `lookup`.
- `lookup` returns nothing under `helm template` and Argo CD, so every sync would make new passwords and break the
  databases. There, create the Secrets first and set `litellm.existingSecret` / `mattermost.existingSecret`:

  ```bash
  oc -n litellm create secret generic litellm --from-literal=master-key="sk-$(openssl rand -hex 16)" \
    --from-literal=db-password="$(openssl rand -hex 16)"
  ```

- The bot Secret is never generated, in any mode.
- Namespaces and volume claims carry `helm.sh/resource-policy: keep`: an uninstall keeps the data.

## OpenShift and Kubernetes

- `global.platform=openshift` (default): Routes with edge TLS; no `runAsUser`, the restricted SCC picks the UID.
- `global.platform=kubernetes`: Ingresses (`ingress.className`, `ingress.tlsSecret`, a host per component) and the
  images' users and `fsGroup` from `podSecurityContext`.
- Both: every container drops all capabilities, no privilege escalation, `RuntimeDefault` seccomp.

## Values

| Value | Default | What |
|---|---|---|
| `global.platform` | `openshift` | `openshift` or `kubernetes` |
| `global.imageRegistry` | `""` | mirror that replaces every image's registry, tag and digest kept |
| `global.imagePullSecrets`, `imagePullSecrets` | `[]` | pull secrets for every pod |
| `storageClass` | `""` | class of every volume claim; empty = cluster default |
| `bot.enabled` | `true` | the `/llm` bot |
| `bot.litellmUrl` | `""` | LiteLLM base URL; empty = `http://litellm.<litellm.namespace.name>.svc:4000` |
| `bot.existingSecret` | `llm-budget-bot` | `litellm-key`, `slash-token`, optional `chat-key` |
| `bot.chatModel` | `""` | model for `/llm <question>`; empty = table only |
| `bot.caBundle.configMap` | `""` | trust bundle for an https LiteLLM (sets `SSL_CERT_FILE`) |
| `bot.expose.enabled`, `.host` | `false` | Route/Ingress to the bot |
| `bot.namespace` | `llm-budget-bot`, create | `create: false` when the namespace exists |
| `litellm.enabled`, `mattermost.enabled` | `false` | the gateway and the chat, each with Postgres |
| `*.existingSecret`, `*.host`, `*.storage`, `*.resources` | | per component |
| `litellm.models` | one sandbox model | LiteLLM `model_list` |
| `llmSim`, `teams`, `lifecycle` `.enabled` | `false` | sandbox simulators |

Checks: `bash tests/check-addons-chart.sh` (also in `make check`).
