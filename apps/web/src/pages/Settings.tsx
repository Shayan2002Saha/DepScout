import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useSession } from "../App";
import { type ConfigRequest, type ProviderConfig, api, testing, timing } from "../api";
import { when } from "./Run";

const OWN_ADDRESS = ""; // "the provider's own address" (openai: api.openai.com)

/** Model settings (DS-85): admins add, test and remove them; every user picks one on Ask. A key
 * is sent once, never shown. */
export function Settings() {
  const session = useSession();
  const queries = useQueryClient();
  const list = useQuery({
    queryKey: ["configs"],
    queryFn: api.configs,
    // While a Test connection waits for its answer, ask again.
    refetchInterval: (query) =>
      query.state.data?.configs.some(testing) ? timing.pollMs : false,
  });
  const refresh = () => queries.invalidateQueries({ queryKey: ["configs"] });
  const remove = useMutation({
    mutationFn: (id: string) => api.removeConfig(session.csrf_token, id),
    onSuccess: refresh,
  });
  const test = useMutation({
    mutationFn: (id: string) => api.testConfig(session.csrf_token, id),
    onSuccess: refresh,
  });

  if (list.isPending) return <p>Loading…</p>;
  if (list.error) return <p className="error">{list.error.message}</p>;
  const { allowed, can_manage, providers, base_urls, configs } = list.data;
  return (
    <>
      <h1>Model settings</h1>
      {!allowed ? (
        <p className="muted">
          This DepScout runs every assessment with its own model; it has no other model settings.
        </p>
      ) : !can_manage ? (
        <p className="muted">
          Model settings are managed by DepScout's admins. You can choose one of them when you
          ask about a package.
        </p>
      ) : (
        <>
          <p className="muted">
            The models everyone can choose when they ask about a package, with an API key if one is
            needed. A key is sent once, stored encrypted, and never shown again: only its last four
            characters, and only to admins. What a run reads, including package code, goes to the
            model it uses.
          </p>
          {configs.length === 0 ? (
            <p>No settings yet.</p>
          ) : (
            <table className="runs">
              <thead>
                <tr>
                  <th>Setting</th>
                  <th>Model</th>
                  <th>Key</th>
                  <th>Test</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {configs.map((c) => (
                  <tr key={c.id}>
                    <td>{c.label}</td>
                    <td>
                      {c.provider} · {c.model}
                      <span className="hint">{c.base_url}</span>
                    </td>
                    <td>{c.key_last4 ? `…${c.key_last4}` : <span className="muted">none</span>}</td>
                    <td>
                      <TestResult config={c} />
                      <button type="button" className="secondary"
                              onClick={() => test.mutate(c.id)}
                              disabled={testing(c) || test.isPending}>
                        Test
                      </button>
                    </td>
                    <td>
                      <button type="button" className="secondary"
                              onClick={() => remove.mutate(c.id)} disabled={remove.isPending}>
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {test.error && <p className="error" role="alert">{test.error.message}</p>}
          {remove.error && <p className="error" role="alert">{remove.error.message}</p>}
          <AddSetting providers={providers} addresses={base_urls} onAdded={refresh} />
        </>
      )}
    </>
  );
}

function TestResult({ config }: { config: ProviderConfig }) {
  if (testing(config)) return <span className="muted">Testing…</span>;
  if (config.test_passed === null) return <span className="muted">Not tested</span>;
  return (
    <span className={config.test_passed ? "status-completed" : "status-failed"}
          title={config.test_detail ?? ""}>
      {config.test_passed ? "Works" : "Failed"}
      <span className="hint">
        {config.test_detail} {when(config.tested_at)}
      </span>
    </span>
  );
}

function AddSetting(props: { providers: string[]; addresses: string[]; onAdded: () => void }) {
  const session = useSession();
  const [label, setLabel] = useState("");
  const [provider, setProvider] = useState(props.providers[0] ?? "");
  const [model, setModel] = useState("");
  const [address, setAddress] = useState(props.addresses[0] ?? OWN_ADDRESS);
  const [key, setKey] = useState("");
  const add = useMutation({
    mutationFn: (config: ConfigRequest) => api.addConfig(session.csrf_token, config),
    onSuccess: () => {
      setKey(""); // the key leaves the page once saved
      setLabel("");
      setModel("");
      props.onAdded();
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const config: ConfigRequest = { label: label.trim(), provider, model: model.trim() };
    if (address !== OWN_ADDRESS) config.base_url = address;
    if (key) config.api_key = key;
    add.mutate(config);
  }

  return (
    <form onSubmit={onSubmit} className="form">
      <h2>Add a setting</h2>
      <label>
        Name
        <input value={label} onChange={(e) => setLabel(e.target.value)} required maxLength={100}
               placeholder="My GPU box" autoComplete="off" />
      </label>
      <label>
        Provider
        <select value={provider} onChange={(e) => setProvider(e.target.value)}>
          {props.providers.map((p) => (
            <option key={p} value={p}>{p === "openai" ? "OpenAI-compatible" : p}</option>
          ))}
        </select>
      </label>
      <label>
        Model
        <input value={model} onChange={(e) => setModel(e.target.value)} required maxLength={200}
               placeholder="qwen3.5:4b" autoComplete="off" spellCheck={false} />
      </label>
      <label>
        Address <span className="muted">(only those this DepScout allows)</span>
        <select value={address} onChange={(e) => setAddress(e.target.value)}>
          {provider === "openai" && <option value={OWN_ADDRESS}>OpenAI (api.openai.com)</option>}
          {props.addresses.map((a) => (
            <option key={a} value={a}>{a}</option>
          ))}
        </select>
      </label>
      <label>
        API key <span className="muted">(optional; sent once, never shown again)</span>
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)}
               autoComplete="off" spellCheck={false} maxLength={500} />
      </label>
      <button type="submit" disabled={add.isPending || !label.trim() || !model.trim()}>
        {add.isPending ? "Saving…" : "Add setting"}
      </button>
      {add.error && <p className="error" role="alert">{add.error.message}</p>}
    </form>
  );
}
