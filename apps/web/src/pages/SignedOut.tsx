import { useLocation } from "react-router";
import { BASE, type SignedOut as Answer } from "../api";

// The App API's own words (DS-58); used as is when the page is opened directly.
const MESSAGE =
  "You're still signed in to DepScout in this browser. To sign out completely, use your account page.";
const ACCOUNT_URL = "/auth/realms/depscout/account";

export function SignedOut() {
  const answer = useLocation().state as Answer | null;
  return (
    <main className="page narrow">
      <h1>You've signed out of the web app</h1>
      <p>{answer?.message ?? MESSAGE}</p>
      <p>
        <a href={answer?.account_url ?? ACCOUNT_URL}>Your account page</a> also lists the apps
        connected to DepScout, such as Claude Desktop, and can remove their access.
      </p>
      <p>
        <a href={`${BASE}/login`}>Sign in again</a>
      </p>
    </main>
  );
}
