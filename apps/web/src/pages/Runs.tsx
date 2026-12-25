import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api";
import { State, when } from "./Run";

export function Runs() {
  const runs = useQuery({ queryKey: ["runs"], queryFn: api.runs });
  if (runs.isPending) return <p>Loading…</p>;
  if (runs.error) return <p className="error">{runs.error.message}</p>;
  return (
    <>
      <h1>My runs</h1>
      {runs.data.length === 0 ? (
        <p className="muted">
          No runs yet. <Link to="/">Ask about a package.</Link>
        </p>
      ) : (
        <table className="runs">
          <thead>
            <tr>
              <th>Package</th>
              <th>State</th>
              <th>Submitted</th>
            </tr>
          </thead>
          <tbody>
            {runs.data.map((run) => (
              <tr key={run.id}>
                <td>
                  <Link to={`/runs/${run.id}`}>
                    {run.package} {run.version ?? "(latest)"}
                  </Link>
                  {!run.mine && <span className="muted"> · a team member's run</span>}
                </td>
                <td>
                  <State state={run.state} />
                </td>
                <td>{when(run.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
