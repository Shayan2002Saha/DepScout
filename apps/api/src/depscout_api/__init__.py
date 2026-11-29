"""DepScout's App API: the web app's backend-for-frontend (DS-58, ADR-0006).

It does the Keycloak login on the server and keeps the tokens there; the browser only ever gets
an opaque, ``HttpOnly`` session cookie. Everything is served under ``/app`` behind the proxy.
"""
