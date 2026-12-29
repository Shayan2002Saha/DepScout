import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { NavLink, Outlet, type RouteObject, useNavigate } from "react-router";
import { ApiError, BASE, MANAGER_ROLE, type Session, api } from "./api";
import { Ask } from "./pages/Ask";
import { Run } from "./pages/Run";
import { Runs } from "./pages/Runs";
import { Settings } from "./pages/Settings";
import { SignedOut } from "./pages/SignedOut";

const SessionContext = createContext<Session | null>(null);

/** The signed-in user's session: inside the signed-in pages, always there. */
export function useSession(): Session {
  const session = useContext(SessionContext);
  if (session === null) throw new Error("useSession outside the signed-in pages");
  return session;
}

/** The pages that need a sign-in: without one, the sign-in screen instead. */
export function SignedIn() {
  const session = useQuery({ queryKey: ["session"], queryFn: api.session });
  const queries = useQueryClient();
  const navigate = useNavigate();
  const signOut = useMutation({
    mutationFn: () => api.signOut(session.data!.csrf_token),
    onSuccess: (answer) => {
      queries.clear(); // nothing of this sign-in stays in the page
      navigate("/signed-out", { state: answer });
    },
  });

  if (session.isPending) return <p className="page">Loading…</p>;
  if (session.error) {
    if (session.error instanceof ApiError && session.error.status === 401) return <SignIn />;
    return <p className="page error">DepScout couldn't be reached: {session.error.message}</p>;
  }
  return (
    <SessionContext.Provider value={session.data}>
      <header className="bar">
        <strong>DepScout</strong>
        <nav>
          <NavLink to="/" end>
            Ask
          </NavLink>
          <NavLink to="/runs">My runs</NavLink>
          {session.data.user.roles.includes(MANAGER_ROLE) && (
            <NavLink to="/settings">Model settings</NavLink>
          )}
        </nav>
        <span className="who">{session.data.user.name}</span>
        <button type="button" onClick={() => signOut.mutate()} disabled={signOut.isPending}>
          Sign out
        </button>
      </header>
      {signOut.error && <p className="page error">Sign-out failed: {signOut.error.message}</p>}
      <main className="page">
        <Outlet />
      </main>
    </SessionContext.Provider>
  );
}

export function SignIn() {
  return (
    <main className="page narrow">
      <h1>DepScout</h1>
      <p>Due diligence for PyPI packages, with every finding linked to its evidence.</p>
      {/* A full page load: the App API sends the browser on to Keycloak, which always asks
          for the password. */}
      <a className="button" href={`${BASE}/login`}>
        Sign in
      </a>
    </main>
  );
}

export const routes: RouteObject[] = [
  { path: "/signed-out", element: <SignedOut /> },
  {
    element: <SignedIn />,
    children: [
      { index: true, element: <Ask /> },
      { path: "runs", element: <Runs /> },
      { path: "runs/:id", element: <Run /> },
      { path: "settings", element: <Settings /> },
      { path: "*", element: <p>No such page.</p> },
    ],
  },
];
