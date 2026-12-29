import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Moon, Sun } from "lucide-react";
import { Logo } from "./components/Logo";
import { type ReactNode, createContext, useContext, useState } from "react";
import { NavLink, Outlet, type RouteObject, useNavigate } from "react-router";
import { ApiError, MANAGER_ROLE, type Session, api } from "./api";
import { Button } from "./components/ui/button";
import { type Theme, applyTheme, storedTheme } from "./lib/theme";
import { cn } from "./lib/utils";
import { Ask } from "./pages/Ask";
import { Connect } from "./pages/Connect";
import { Landing } from "./pages/Landing";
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
            <NavItem to="/connect">Connect</NavItem>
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
    <span className="flex items-center gap-2.5 font-display text-lg font-bold tracking-tight">
      <Logo className="h-9 w-9" />
      <span>
        Dep<span className="wordmark-scout">Scout</span>
      </span>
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

/** Signed out: the public landing page (DS-90). */
export function SignIn() {
  return <Landing />;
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
      { path: "connect", element: <Connect /> },
      { path: "*", element: <p>No such page.</p> },
    ],
  },
];
