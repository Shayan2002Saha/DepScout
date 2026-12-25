import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";
import { useSession } from "../App";
import { type RunRequest, api } from "../api";

const MAX_QUESTION = 2000;

export function Ask() {
  const session = useSession();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [version, setVersion] = useState("");
  const [question, setQuestion] = useState("");
  const submit = useMutation({
    mutationFn: (run: RunRequest) => api.submit(session.csrf_token, run),
    onSuccess: (run) => navigate(`/runs/${run.id}`),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const run: RunRequest = { name: name.trim() };
    if (version.trim()) run.version = version.trim();
    if (question.trim()) run.question = question.trim();
    submit.mutate(run);
  }

  return (
    <>
      <h1>Ask about a package</h1>
      <p className="muted">
        DepScout assesses the release with its fixed rules first; the model then looks further and
        writes the report. It never reports a looser outcome than the rules.
      </p>
      <form onSubmit={onSubmit} className="form">
        <label>
          PyPI package
          <input value={name} onChange={(e) => setName(e.target.value)} required
                 placeholder="requests" autoComplete="off" spellCheck={false} />
        </label>
        <label>
          Version <span className="muted">(optional: the latest if empty)</span>
          <input value={version} onChange={(e) => setVersion(e.target.value)}
                 placeholder="2.32.3" autoComplete="off" spellCheck={false} />
        </label>
        <label>
          Your question <span className="muted">(optional)</span>
          <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3}
                    maxLength={MAX_QUESTION} placeholder="Is this version safe to use?" />
        </label>
        <button type="submit" disabled={submit.isPending || !name.trim()}>
          {submit.isPending ? "Submitting…" : "Assess"}
        </button>
        {submit.error && <p className="error" role="alert">{submit.error.message}</p>}
      </form>
    </>
  );
}
