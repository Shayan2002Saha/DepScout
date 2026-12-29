import { useMutation, useQuery } from "@tanstack/react-query";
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
  const [setting, setSetting] = useState(""); // "": the instance's own model
  // The user's own model settings, offered only when there are some (DS-85).
  const settings = useQuery({ queryKey: ["configs"], queryFn: api.configs });
  const choices = settings.data?.allowed ? settings.data.configs : [];
  const submit = useMutation({
    mutationFn: (run: RunRequest) => api.submit(session.csrf_token, run),
    onSuccess: (run) => navigate(`/runs/${run.id}`),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const run: RunRequest = { name: name.trim() };
    if (version.trim()) run.version = version.trim();
    if (question.trim()) run.question = question.trim();
    if (setting) run.provider_config_id = setting;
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
        {choices.length > 0 && (
          <label>
            Model
            <select value={setting} onChange={(e) => setSetting(e.target.value)}>
              <option value="">DepScout's own model</option>
              {choices.map((c) => (
                <option key={c.id} value={c.id}>{`${c.label} (${c.model})`}</option>
              ))}
            </select>
          </label>
        )}
        <button type="submit" disabled={submit.isPending || !name.trim()}>
          {submit.isPending ? "Submitting…" : "Assess"}
        </button>
        {submit.error && <p className="error" role="alert">{submit.error.message}</p>}
      </form>
    </>
  );
}
