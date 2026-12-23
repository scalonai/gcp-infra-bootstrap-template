# Signing in to the platform UIs

How people get into Argo CD, Grafana and Kiali when `access.ui = "iap"`, and the steps to move each UI from
its own built-in login to your Google account. Sections marked **not implemented yet** describe repository
changes that do not exist yet: make them (or ask for them) when you take that step.

## How it works today

Two checks, one after the other:

1. **Identity-Aware Proxy (IAP)**, at Google's load balancer, decides who may open each UI. Each UI has its own
   members in `config.toml`, granted on its hostname only. Nobody else's requests reach the cluster.
2. **The UI's own login**, once inside:
   - Argo CD: `admin`, with the password `foundation/scripts/argocd-password.sh` prints;
   - Grafana: the `admin-user` and `admin-password` in the `platform-grafana-admin` Secret Manager secret,
     in the cluster project (`projects.cluster_id`, for example `example-prod-gke-0`). In the console:
     Security → Secret Manager → `platform-grafana-admin` → Versions → ⋮ → View secret value;
   - Kiali: none. It is read-only, and IAP is its only access control.

If your browser is already signed in to your organization account, the IAP step passes without a prompt.

## Who may open each UI

Give each UI a Google group and manage people in the groups, not in `config.toml`:

1. In admin.google.com, Directory > Groups, create one group per UI, for example `argocd-users@`,
   `grafana-users@` and `mesh-viewers@` your domain, and add their members.
2. In `config.toml`:

   ```toml
   [access]
   ui = "iap"
   argocd_members = ["group:argocd-users@example.com"]
   grafana_members = ["group:grafana-users@example.com"]
   kiali_members = ["group:mesh-viewers@example.com"]
   ```

   Members must be in the organization's domain (`organization.domain`): `make configure` refuses others,
   because the organization policy would refuse them at deploy time anyway. An empty list lets nobody in.
3. Run `foundation/scripts/bootstrap.sh`: it commits and pushes the change, and runs the deploy.

After that, adding or removing someone in a group needs no change here: IAP checks group membership itself,
and changes take effect within minutes. A refused user sees a 403 page from IAP.

## The role model inside the UIs

Once the UIs sign people in with Google (the sections below), the intended roles are:

- everyone who gets past IAP is read-only: the Argo CD `readonly` role (already `policy.default`), the Grafana
  Viewer role, and Kiali, which is read-only for everyone;
- a short list of named administrators gets the Argo CD `admin` role and the Grafana Admin role.

The UIs learn your email from Google, not your groups, so these roles are listed by email. Roles from
Google groups inside the UIs would need a service account with domain-wide delegation, granted in
admin.google.com, so that Argo CD's login service can read the directory. That is a broad permission and a
second manual step, so this design does not use it: the groups decide who gets in, and the email lists decide
who administers.

## Argo CD: sign in with Google

Argo CD needs an OAuth client of its own. Google offers no API to create one: it is made by hand in the
Cloud console, once. Rebuilding the cluster reuses it, because it lives in the cluster project, which the
teardown keeps, and the hostname does not change.

### 1. Create the OAuth client (console, once)

Sign in to console.cloud.google.com as an account with the Owner role, or the OAuth Config Editor and Secret
Manager Admin roles, on the cluster project (`projects.cluster_id`, for example `example-prod-gke-0`). Select that project, then open
**Google Auth Platform**.

1. If the project has no branding yet, choose **Get started** and fill it in:
   - App name: for example `Platform UIs`;
   - User support email: your address or a group's;
   - Audience: **Internal**, so only accounts of your organization can sign in;
   - Contact information: your address. Accept the policy and create.
2. Open **Clients**, then **Create client**:
   - Application type: **Web application**;
   - Name: `argocd`;
   - Authorized redirect URIs: `https://argocd.prod.infra.example.com/auth/callback`
     (`argocd.<key>.<edge.domain>`), one per cluster;
   - leave Authorized JavaScript origins empty, and create.
3. Copy the **Client ID** and the **Client secret** from the dialog before you close it. Google does not show
   the secret again: if it is lost, add a new secret to the client and disable the old one.

### 2. Store the secret (console, once)

In the same project, open **Secret Manager**, **Create secret**:

- Name: `platform-argocd-oidc`. The `platform-` prefix is what lets External Secrets read it; no other
  permission is needed;
- Secret value: the client secret only, with no newline;
- leave the other settings as they are, and create.

The client ID is not secret: it goes in `config.toml` (step 3).

### 3. Repository changes (not implemented yet)

- `config.toml`: `access.argocd_oidc_client_id` (the client ID, empty for "off") and `access.argocd_admins`
  (emails), propagated by `configure.py` to each cluster's `gitops/platform/values-<key>.yaml`.
- An ExternalSecret in `argocd` (platform-secrets chart) that copies `platform-argocd-oidc` into a Secret
  `argocd-oidc`, key `clientSecret`, labelled `app.kubernetes.io/part-of: argocd` so Argo CD may read it.
- Argo CD settings, from the platform chart's `argocd` Application (not `gitops/components/argocd/values.yaml`,
  which layer 3 also installs before External Secrets exists):

  ```yaml
  configs:
    cm:
      url: https://argocd.prod.infra.example.com   # the cluster's: argocd.<key>.<edge.domain>
      oidc.config: |
        name: Google
        issuer: https://accounts.google.com
        clientID: <access.argocd_oidc_client_id>
        clientSecret: $argocd-oidc:clientSecret
        requestedScopes: [openid, profile, email]
    rbac:
      policy.default: role:readonly
      scopes: '[email]'
      policy.csv: |
        g, you@example.com, role:admin
  ```

- Tests: the rendered settings, and that the client secret only ever comes from the Secret.

### 4. Check it, then turn off `admin`

1. Open `https://argocd.prod.infra.example.com`: the login page shows **Log in via Google**. Sign in and check
   that your email (top left, User Info) has the expected role.
2. Then decide about `admin`. Setting `admin.enabled: false` in `gitops/components/argocd/values.yaml`
   removes the shared login. Layer 3 installs that same file, so rebuilt clusters start without `admin` too,
   and Google sign-in works once the platform has synced. Leaving it enabled keeps a break-glass login
   (`foundation/scripts/argocd-password.sh`), whose page IAP still hides from everyone else.

## Grafana: sign in from IAP's signed token

Grafana can trust the token IAP adds to every request (`x-goog-iap-jwt-assertion`). It is signed by
Google, so unlike IAP's plain identity headers it cannot be forged, and it needs no OAuth client and no
console step.

### Repository changes (not implemented yet)

- `config.toml`: `access.grafana_admins` (emails).
- Grafana settings (`grafana.ini` in the metrics values):

  ```ini
  [auth.jwt]
  enabled = true
  header_name = X-Goog-Iap-Jwt-Assertion
  username_claim = email
  email_claim = email
  jwk_set_url = https://www.gstatic.com/iap/verify/public_key-jwk
  cache_ttl = 60m
  expect_claims = {"iss": "https://cloud.google.com/iap", "hd": "example.com"}
  auto_sign_up = true
  role_attribute_path = contains(['you@example.com'], email) && 'Admin' || 'Viewer'
  ```

- `expect_claims` accepts only IAP tokens for accounts of your organization (`hd`). A stricter check also
  pins the token's audience, `/projects/<project number>/global/backendServices/<id>`, but that ID belongs
  to a load balancer backend that GKE creates, so it changes with every rebuild: pinning it means a script
  that reads it after each deploy. Without it, the protection is that only the ingress gateway can reach
  Grafana (the `allow-ingress-gateway` NetworkPolicy).
- Keep the `admin` login as break-glass.
- Check with an account in `access.grafana_admins` and one outside it, on the Grafana version deployed:
  some versions needed `auto_sign_up = true` to let new users in.

## Kiali

Nothing to set up. Kiali runs read-only with no login (`auth.strategy: anonymous`), and IAP decides who
reaches it. Giving Kiali write access would need its own OpenID login and another OAuth client; this
design does not do that.

## Break-glass

- Argo CD: `foundation/scripts/argocd-password.sh` prints the `admin` password while `admin` is enabled.
- Grafana: the `platform-grafana-admin` secret in Secret Manager, in the cluster project
  (`projects.cluster_id`, for example `example-prod-gke-0`).
- Locked out by IAP (a wrong group, for example): fix `config.toml` or the group and deploy again. The UIs
  stay reachable inside the cluster with `kubectl port-forward` regardless of IAP.
