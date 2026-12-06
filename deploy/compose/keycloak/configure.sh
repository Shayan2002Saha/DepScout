#!/bin/bash
# Settings Keycloak's realm import can't hold, or that realms imported earlier lack, applied
# after every start (DS-51). Idempotent: each step checks first, so running it again changes
# nothing. Runs in the `keycloak-config` one-shot service, with Keycloak's own admin tool (kcadm),
# as the bootstrap admin. Keycloak imports the realm file only on its first start, so changes to
# an existing realm belong here, not only in depscout-realm.json.
set -euo pipefail

REALM=depscout
# kcadm keeps its login in a file; the container's filesystem is read-only, so use /tmp.
KCADM_CONFIG=${KCADM_CONFIG:-/tmp/kcadm.config}
kcadm() { /opt/keycloak/bin/kcadm.sh "$@" --config "$KCADM_CONFIG"; }
KCADM=kcadm
"$KCADM" config credentials --server "${KEYCLOAK_URL:-http://keycloak:8080/auth}" \
  --realm master --user admin --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null

id_of() { "$KCADM" get "$1" -r "$REALM" "${@:2}" --fields id --format csv --noquotes | head -n1; }
# kcadm ignores a name filter on client scopes and lists them all: match the name exactly.
scope_id() {
  local id name  # plain bash: the Keycloak image has no awk
  while IFS=, read -r id name; do
    if [ "$name" = "$1" ]; then echo "$id"; fi
  done < <("$KCADM" get client-scopes -r "$REALM" --fields id,name --format csv --noquotes)
}

# The account page (account-console): Keycloak creates this client itself, and with our
# explicit list of client scopes it gets none, so its tokens carry no user ID and no account
# roles, and the page fails ("Something went wrong"). Give it the scopes it needs, and a mapper
# for its account roles (our own `roles` scope maps realm roles only, on purpose).
CLIENT=$(id_of clients -q clientId=account-console)
for scope in basic roles profile; do
  SCOPE=$(scope_id "$scope")
  [ -n "$SCOPE" ] || { echo "client scope $scope not found" >&2; exit 1; }
  if ! "$KCADM" get "clients/$CLIENT/default-client-scopes" -r "$REALM" --fields name --format csv --noquotes | grep -qx "$scope"; then
    "$KCADM" update "clients/$CLIENT/default-client-scopes/$SCOPE" -r "$REALM" >/dev/null
    echo "account-console: added default scope $scope"
  fi
done
if ! "$KCADM" get "clients/$CLIENT/protocol-mappers/models" -r "$REALM" --fields name --format csv --noquotes | grep -qx "account roles"; then
  "$KCADM" create "clients/$CLIENT/protocol-mappers/models" -r "$REALM" \
    -s name="account roles" -s protocol=openid-connect \
    -s protocolMapper=oidc-usermodel-client-role-mapper \
    -s 'config."usermodel.clientRoleMapping.clientId"=account' \
    -s 'config."claim.name"=resource_access.${client_id}.roles' \
    -s 'config.multivalued=true' -s 'config."jsonType.label"=String' \
    -s 'config."access.token.claim"=true' -s 'config."id.token.claim"=false' \
    -s 'config."userinfo.token.claim"=false' >/dev/null 2>&1
  echo "account-console: added the account roles mapper"
fi
# DepScout's login theme (themes/depscout): the consent page links to the account page and to
# sign-out. The realm file names it too, for new installs; this covers realms imported before.
if [ "$("$KCADM" get "realms/$REALM" --fields loginTheme --format csv --noquotes)" != "depscout" ]; then
  "$KCADM" update "realms/$REALM" -s loginTheme=depscout
  echo "realm: login theme set to depscout"
fi

# The event log, for the operator's troubleshooting (who signed in, out, refreshed, gave or
# revoked consent, with which app, when). Kept 7 days in Keycloak's database, then deleted; seen
# only in Keycloak's own admin console (the master realm's admin), never by DepScout's roles and
# never in DepScout's web app. No admin-action log. Events hold time, user, app and IP address,
# never passwords or tokens.
EVENT_TYPES='["LOGIN","LOGIN_ERROR","LOGOUT","LOGOUT_ERROR","CODE_TO_TOKEN","CODE_TO_TOKEN_ERROR","REFRESH_TOKEN","REFRESH_TOKEN_ERROR","GRANT_CONSENT","REVOKE_GRANT","CLIENT_REGISTER","CLIENT_DELETE"]'
EVENT_DAYS=7
events=$("$KCADM" get events/config -r "$REALM" --fields eventsEnabled,eventsExpiration --format csv --noquotes)
if [ "$events" != "true,$(( EVENT_DAYS * 86400 ))" ]; then
  "$KCADM" update events/config -r "$REALM" -s eventsEnabled=true \
    -s eventsExpiration=$(( EVENT_DAYS * 86400 )) -s "enabledEventTypes=$EVENT_TYPES" \
    -s adminEventsEnabled=false
  echo "realm: event log on, kept $EVENT_DAYS days"
fi

# The web app's client (DS-58): its backend signs people in (authorization code with PKCE) and
# keeps their tokens on the server. The realm file has it for new installs; this adds it to
# realms imported earlier, and keeps its callback address and secret in line with .env.
WEB_CALLBACK="https://${DEPSCOUT_PUBLIC_HOST:-localhost}/app/callback"
WEB=$(id_of clients -q clientId=depscout-web)
if [ -z "$WEB" ]; then
  cat > /tmp/depscout-web.json <<EOF
{
  "clientId": "depscout-web",
  "name": "DepScout web app",
  "description": "The web app's backend (App API, DS-58): signs people in and keeps their tokens on the server",
  "enabled": true, "publicClient": false, "clientAuthenticatorType": "client-secret",
  "secret": "${DEPSCOUT_WEB_CLIENT_SECRET}",
  "standardFlowEnabled": true, "implicitFlowEnabled": false, "directAccessGrantsEnabled": false,
  "serviceAccountsEnabled": false, "consentRequired": false, "frontchannelLogout": false,
  "protocol": "openid-connect",
  "redirectUris": ["${WEB_CALLBACK}"], "webOrigins": [],
  "attributes": {"pkce.code.challenge.method": "S256", "post.logout.redirect.uris": ""},
  "defaultClientScopes": ["basic", "roles", "profile"], "optionalClientScopes": [],
  "protocolMappers": [
    {"name": "teams (groups)", "protocol": "openid-connect",
     "protocolMapper": "oidc-group-membership-mapper",
     "config": {"full.path": "true", "claim.name": "groups", "id.token.claim": "true",
                "access.token.claim": "false", "userinfo.token.claim": "false",
                "introspection.token.claim": "false"}},
    {"name": "realm roles (ID token)", "protocol": "openid-connect",
     "protocolMapper": "oidc-usermodel-realm-role-mapper",
     "config": {"claim.name": "realm_access.roles", "jsonType.label": "String",
                "multivalued": "true", "id.token.claim": "true", "access.token.claim": "false",
                "userinfo.token.claim": "false", "introspection.token.claim": "false"}}
  ]
}
EOF
  "$KCADM" create clients -r "$REALM" -f /tmp/depscout-web.json >/dev/null
  rm -f /tmp/depscout-web.json
  echo "depscout-web: created"
else
  if [ "$("$KCADM" get "clients/$WEB" -r "$REALM" --fields redirectUris --format csv --noquotes)" != "$WEB_CALLBACK" ]; then
    "$KCADM" update "clients/$WEB" -r "$REALM" -s "redirectUris=[\"$WEB_CALLBACK\"]"
    echo "depscout-web: callback set to $WEB_CALLBACK"
  fi
  if [ "$("$KCADM" get "clients/$WEB/client-secret" -r "$REALM" --fields value --format csv --noquotes)" != "$DEPSCOUT_WEB_CLIENT_SECRET" ]; then
    "$KCADM" update "clients/$WEB" -r "$REALM" -s "secret=$DEPSCOUT_WEB_CLIENT_SECRET"
    echo "depscout-web: secret updated from .env"
  fi
fi

# The agent's client (DS-53, DS-59): exchanges a user's web-app token for one to DepScout's MCP
# server (standard token exchange), with a refresh token tied to the user's sign-in. No sign-in
# flows of its own. The web app's tokens name it in their audience, which allows the exchange.
AGENT=$(id_of clients -q clientId=depscout-agent)
if [ -z "$AGENT" ]; then
  cat > /tmp/depscout-agent.json <<EOF
{
  "clientId": "depscout-agent",
  "name": "DepScout agent",
  "description": "Runs assessments for a user (DS-53, DS-59): exchanges the user's web-app token for one to DepScout's MCP server, renewable only while the user is signed in",
  "enabled": true, "publicClient": false, "clientAuthenticatorType": "client-secret",
  "secret": "${DEPSCOUT_AGENT_CLIENT_SECRET}",
  "standardFlowEnabled": false, "implicitFlowEnabled": false, "directAccessGrantsEnabled": false,
  "serviceAccountsEnabled": false, "consentRequired": false, "frontchannelLogout": false,
  "protocol": "openid-connect",
  "attributes": {"standard.token.exchange.enabled": "true",
                 "standard.token.exchange.enableRefreshRequestedTokenType": "SAME_SESSION"},
  "defaultClientScopes": ["basic", "roles"],
  "optionalClientScopes": ["registry:read", "vuln:read", "analysis:static", "assess:run", "jobs:read"]
}
EOF
  "$KCADM" create clients -r "$REALM" -f /tmp/depscout-agent.json >/dev/null
  rm -f /tmp/depscout-agent.json
  echo "depscout-agent: created"
elif [ "$("$KCADM" get "clients/$AGENT/client-secret" -r "$REALM" --fields value --format csv --noquotes)" != "$DEPSCOUT_AGENT_CLIENT_SECRET" ]; then
  "$KCADM" update "clients/$AGENT" -r "$REALM" -s "secret=$DEPSCOUT_AGENT_CLIENT_SECRET"
  echo "depscout-agent: secret updated from .env"
fi
WEB=$(id_of clients -q clientId=depscout-web)
if ! "$KCADM" get "clients/$WEB/protocol-mappers/models" -r "$REALM" --fields name --format csv --noquotes | grep -qx "audience depscout-agent"; then
  "$KCADM" create "clients/$WEB/protocol-mappers/models" -r "$REALM" \
    -s name="audience depscout-agent" -s protocol=openid-connect \
    -s protocolMapper=oidc-audience-mapper \
    -s 'config."included.client.audience"=depscout-agent' \
    -s 'config."access.token.claim"=true' -s 'config."id.token.claim"=false' \
    -s 'config."introspection.token.claim"=true' >/dev/null
  echo "depscout-web: tokens now name depscout-agent in their audience"
fi

# Self-registered apps (MCP clients registering themselves, DS-36) never expire, and the realm
# allows 100 (the anti-abuse limit): unused ones would pile up until no one can connect a new
# app. Keycloak doesn't record when an app was last used, so this does: an app with no sessions
# and no offline logins gets an "unused since" note; one used again loses it; one still unused
# DEPSCOUT_UNUSED_APP_DAYS (default 7) days later is deleted. Offline logins last at most a day,
# so an app with none really is unused. Only self-registered apps are ever considered: their
# client ID is a random ID equal to Keycloak's internal one; DepScout's own clients and
# Keycloak's built-in ones have names. DEPSCOUT_CLEANUP_DRY_RUN=1 only reports.
cleanup_unused_apps() {
  local keep_days=${DEPSCOUT_UNUSED_APP_DAYS:-7} now id client_id name since sessions
  now=$(date +%s)
  while IFS=, read -r id client_id name; do
    [[ "$client_id" == "$id" && "$id" =~ ^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$ ]] || continue
    sessions=$(( $("$KCADM" get "clients/$id/session-count" -r "$REALM" --fields count --format csv --noquotes) +
                 $("$KCADM" get "clients/$id/offline-session-count" -r "$REALM" --fields count --format csv --noquotes) ))
    since=$("$KCADM" get "clients/$id" -r "$REALM" --fields 'attributes(depscout.unused.since)' --format csv --noquotes 2>/dev/null || true)
    if [ "$sessions" -gt 0 ]; then
      if [ -n "$since" ]; then
        "$KCADM" update "clients/$id" -r "$REALM" -s 'attributes."depscout.unused.since"=' >/dev/null
      fi
    elif [ -z "$since" ]; then
      "$KCADM" update "clients/$id" -r "$REALM" -s "attributes.\"depscout.unused.since\"=$now" >/dev/null
    elif (( now - since > keep_days * 86400 )); then
      if [ "${DEPSCOUT_CLEANUP_DRY_RUN:-0}" = "1" ]; then
        echo "would delete unused app: ${name:-unnamed} ($id)"
      else
        "$KCADM" delete "clients/$id" -r "$REALM"
        echo "deleted unused app: ${name:-unnamed} ($id), unused for over $keep_days days"
      fi
    fi
  done < <("$KCADM" get clients -r "$REALM" --fields id,clientId,name --format csv --noquotes)
}
cleanup_unused_apps

# Development email (DS-56): when the `mail` profile runs Mailpit (its name resolves on the `mail`
# network), send the realm's email there, unless a mail server is already set. Only Mailpit is
# ever set here; a real mail server is entered in Keycloak's admin console (EXPLANATION §5.5),
# and this never replaces it.
if getent hosts mailpit >/dev/null 2>&1; then
  if ! "$KCADM" get "realms/$REALM" --fields smtpServer | grep -q '"host"'; then
    "$KCADM" update "realms/$REALM" -s smtpServer.host=mailpit -s smtpServer.port=1025 \
      -s smtpServer.from=noreply@depscout.invalid -s smtpServer.fromDisplayName=DepScout
    echo "realm: email goes to Mailpit"
  fi
fi

echo "keycloak configured"
