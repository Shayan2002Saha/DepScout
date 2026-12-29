import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Moon, ShieldCheck, Sun } from "lucide-react";
import { type ReactNode, createContext, useContext, useState } from "react";
import { NavLink, Outlet, type RouteObject, useNavigate } from "react-router";
import { ApiError, BASE, MANAGER_ROLE, type Session, api } from "./api";
import { Button } from "./components/ui/button";
import { type Theme, applyTheme, storedTheme } from "./lib/theme";
import { cn } from "./lib/utils";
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
  const admin = session.data.user.roles.includes(MANAGER_ROLE);
  return (
    <SessionContext.Provider value={session.data}>
      <header className="sticky top-0 z-40 border-b border-line bg-bg/85 backdrop-blur">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-5 py-3">
          <Brand />
          <nav aria-label="Main" className="flex flex-1 flex-wrap items-center gap-1 text-sm">
            <NavItem to="/" end>
              Ask
            </NavItem>
            <NavItem to="/runs">Runs</NavItem>
            {admin && <NavItem to="/settings">Model settings</NavItem>}
          </nav>
          <div className="flex items-center gap-2">
            <ThemeSwitch />
            <span className="hidden text-sm text-muted sm:inline">{session.data.user.name}</span>
            <Button variant="outline" size="sm" onClick={() => signOut.mutate()}
                    disabled={signOut.isPending}>
              Sign out
            </Button>
          </div>
        </div>
      </header>
      {signOut.error && <p className="page error">Sign-out failed: {signOut.error.message}</p>}
      <main className="page">
        <Outlet />
      </main>
    </SessionContext.Provider>
  );
}

/** The DepScout mark: a shield, and the name. */
export function Brand() {
  return (
    <span className="flex items-center gap-2 font-semibold tracking-tight">
      <span className="grid h-7 w-7 place-items-center rounded-md bg-accent-soft text-accent">
        <ShieldCheck className="h-4 w-4" aria-hidden />
      </span>
      DepScout
    </span>
  );
}

function NavItem({ to, end, children }: { to: string; end?: boolean; children: ReactNode }) {
  return (
    <NavLink
      to={to}
      end={end}
      className={({ isActive }) =>
        cn(
          "rounded-md px-3 py-1.5 text-muted no-underline hover:text-fg",
          isActive && "bg-panel-raised text-fg",
        )
      }
    >
      {children}
    </NavLink>
  );
}

/** Dark or light; remembered in this browser. */
export function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(storedTheme);
  const next = theme === "dark" ? "light" : "dark";
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={`Switch to the ${next} theme`}
      title={`Switch to the ${next} theme`}
      onClick={() => {
        applyTheme(next);
        setTheme(next);
      }}
    >
      {theme === "dark" ? <Sun className="h-4 w-4" aria-hidden /> : <Moon className="h-4 w-4" aria-hidden />}
    </Button>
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
