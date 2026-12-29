import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  Cpu,
  KeyRound,
  Loader2,
  Lock,
  Plus,
  Server,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import { useSession } from "../App";
import { type ConfigRequest, type ProviderConfig, api, testing, timing } from "../api";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Card } from "../components/ui/card";
import { Input } from "../components/ui/input";
import { cn } from "../lib/utils";
import { when } from "./Run";

const OWN_ADDRESS = ""; // "the provider's own address" (openai: api.openai.com)

const PROVIDER_NAMES: Record<string, string> = { openai: "OpenAI-compatible", ollama: "Ollama" };

/** Model settings (DS-85, DS-94): admins add, test and remove them; every user picks one on Ask.
 * A key is sent once and never shown again. */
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

  if (list.isPending) {
    return (
      <p className="flex items-center gap-2 text-muted">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Loading…
      </p>
    );
  }
  if (list.error) {
    return (
      <p role="alert" className="error">
        {list.error.message}
      </p>
    );
  }
  const { allowed, can_manage, providers, base_urls, configs } = list.data;
  return (
    <div className="mx-auto max-w-5xl">
      <p className="m-0 font-mono text-xs tracking-widest text-accent uppercase">Admin</p>
      <h1 className="mt-2 mb-2 text-3xl font-semibold tracking-tight sm:text-4xl">
        Model <span className="headline-gradient">settings</span>
      </h1>
      {!allowed ? (
        <p className="m-0 max-w-2xl text-muted">
          This DepScout runs every assessment with its own model; it has no other model settings.
        </p>
      ) : !can_manage ? (
        <p className="m-0 max-w-2xl text-muted">
          Model settings are managed by DepScout's admins. You can choose one of them when you ask
          about a package.
        </p>
      ) : (
        <>
          <p className="m-0 max-w-2xl text-muted">
            The models everyone can choose when they ask about a package. What a run reads,
            including package code, goes to the model it uses.
          </p>
          <div className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
            <section aria-labelledby="settings-list" className="grid content-start gap-3">
              <h2 id="settings-list" className="m-0 text-base font-semibold">
                Settings <span className="font-normal text-muted">({configs.length})</span>
              </h2>
              {configs.length === 0 ? (
                <Card className="p-8 text-center">
                  <Cpu className="mx-auto h-8 w-8 text-muted" aria-hidden />
                  <p className="mt-3 mb-0 font-medium">No settings yet</p>
                  <p className="m-0 mt-1 text-sm text-muted">
                    Until you add one, every run uses DepScout's own model.
                  </p>
                </Card>
              ) : (
                <ul className="m-0 grid list-none gap-3 p-0">
                  {configs.map((c) => (
                    <SettingCard
                      key={c.id}
                      config={c}
                      onTest={() => test.mutate(c.id)}
                      onRemove={() => remove.mutate(c.id)}
                      busy={test.isPending || remove.isPending}
                    />
                  ))}
                </ul>
              )}
              {test.error && (
                <p className="error" role="alert">
                  {test.error.message}
                </p>
              )}
              {remove.error && (
                <p className="error" role="alert">
                  {remove.error.message}
                </p>
              )}
            </section>
            <AddSetting providers={providers} addresses={base_urls} onAdded={refresh} />
          </div>
        </>
      )}
    </div>
  );
}

function SettingCard(props: {
  config: ProviderConfig;
  onTest: () => void;
  onRemove: () => void;
  busy: boolean;
}) {
  const c = props.config;
  const [confirming, setConfirming] = useState(false);
  return (
    <li>
      <Card className="p-5 [box-shadow:var(--card-shadow)]">
        <div className="flex flex-wrap items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent">
            <Cpu className="h-5 w-5" aria-hidden />
          </span>
          <div className="min-w-0 flex-1">
            <h3 className="m-0 text-base font-semibold">{c.label}</h3>
            <p className="m-0 mt-0.5 text-sm text-muted">
              {PROVIDER_NAMES[c.provider] ?? c.provider} ·{" "}
              <span className="font-mono text-fg">{c.model}</span>
            </p>
          </div>
          <TestResult config={c} />
        </div>
        <dl className="m-0 mt-4 grid gap-2 text-sm sm:grid-cols-2">
          <Detail icon={<Server className="h-4 w-4" aria-hidden />} label="Address">
            <span className="font-mono break-all">
              {c.base_url ?? (c.provider === "openai" ? "api.openai.com" : "the provider's default")}
            </span>
          </Detail>
          <Detail icon={<KeyRound className="h-4 w-4" aria-hidden />} label="API key">
            {c.key_last4 ? <span className="font-mono">…{c.key_last4}</span> : <span className="text-muted">No key</span>}
          </Detail>
        </dl>
        {c.test_detail && !testing(c) && (
          <p className={cn("m-0 mt-3 text-xs", c.test_passed ? "text-muted" : "text-avoid")}>
            {c.test_detail}
            {c.tested_at && <span className="text-muted"> · {when(c.tested_at)}</span>}
          </p>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4">
          <Button variant="outline" size="sm" onClick={props.onTest} disabled={testing(c) || props.busy}>
            <Zap className="h-3.5 w-3.5" aria-hidden />
            Test
          </Button>
          {confirming ? (
            <span className="ml-auto flex items-center gap-2 text-sm" role="group" aria-label={`Remove ${c.label}?`}>
              <span className="text-muted">Remove it for everyone?</span>
              <Button size="sm" variant="outline" className="border-avoid/50 text-avoid"
                      onClick={props.onRemove} disabled={props.busy}>
                Remove
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirming(false)}>
                Keep
              </Button>
            </span>
          ) : (
            <Button variant="ghost" size="sm" className="ml-auto text-muted hover:text-avoid"
                    onClick={() => setConfirming(true)}>
              <Trash2 className="h-3.5 w-3.5" aria-hidden />
              Remove…
            </Button>
          )}
        </div>
      </Card>
    </li>
  );
}

function Detail({ icon, label, children }: { icon: ReactNode; label: string; children: ReactNode }) {
  return (
    <div className="flex items-start gap-2">
      <dt className="mt-0.5 text-muted">
        {icon}
        <span className="sr-only">{label}</span>
      </dt>
      <dd className="m-0 min-w-0">{children}</dd>
    </div>
  );
}

function TestResult({ config }: { config: ProviderConfig }) {
  if (testing(config)) {
    return (
      <Badge tone="accent" className="gap-1.5">
        <Loader2 className="h-3 w-3 animate-spin" aria-hidden />
        Testing…
      </Badge>
    );
  }
  if (config.test_passed === null) return <Badge tone="neutral">Not tested</Badge>;
  return config.test_passed ? (
    <Badge tone="clear" className="gap-1"><Check className="h-3 w-3" aria-hidden />Works</Badge>
  ) : (
    <Badge tone="avoid" className="gap-1"><X className="h-3 w-3" aria-hidden />Failed</Badge>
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

  const select =
    "m-0 h-10 w-full rounded-lg border border-line bg-panel px-3 text-sm text-fg focus-visible:border-accent";
  return (
    <Card className="content-start self-start p-6 [box-shadow:var(--card-shadow)]">
      <form onSubmit={onSubmit} className="grid gap-4" aria-labelledby="add-setting">
        <h2 id="add-setting" className="m-0 flex items-center gap-2 text-base font-semibold">
          <Plus className="h-4 w-4 text-accent" aria-hidden /> Add a setting
        </h2>
        <Field label="Name" hint="What people see on Ask, e.g. “Team GPU box”">
          {(id) => (
            <Input id={id} value={label} onChange={(e) => setLabel(e.target.value)} required
                   maxLength={100} placeholder="My GPU box" autoComplete="off" />
          )}
        </Field>
        <Field label="Provider">
          {(id) => (
            <select id={id} className={select} value={provider} onChange={(e) => setProvider(e.target.value)}>
              {props.providers.map((p) => (
                <option key={p} value={p}>{PROVIDER_NAMES[p] ?? p}</option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Model" hint="The model's name at that address">
          {(id) => (
            <Input id={id} value={model} onChange={(e) => setModel(e.target.value)} required
                   maxLength={200} placeholder="qwen3.5:4b" autoComplete="off" spellCheck={false}
                   className="font-mono" />
          )}
        </Field>
        <Field label="Address" hint="Only the addresses this DepScout allows">
          {(id) => (
            <select id={id} className={select} value={address} onChange={(e) => setAddress(e.target.value)}>
              {provider === "openai" && <option value={OWN_ADDRESS}>OpenAI (api.openai.com)</option>}
              {props.addresses.map((a) => (
                <option key={a} value={a}>{a}</option>
              ))}
            </select>
          )}
        </Field>
        <Field label="API key" optional>
          {(id) => (
            <Input id={id} type="password" value={key} onChange={(e) => setKey(e.target.value)}
                   autoComplete="off" spellCheck={false} maxLength={500} className="font-mono" />
          )}
        </Field>
        <p className="m-0 flex gap-2 rounded-lg border border-line bg-bg/40 p-3 text-xs text-muted">
          <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" aria-hidden />
          A key is sent once, stored encrypted, and never shown again: only its last four
          characters, and only to admins.
        </p>
        <Button type="submit" disabled={add.isPending || !label.trim() || !model.trim()}>
          {add.isPending ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Saving…
            </>
          ) : (
            "Add setting"
          )}
        </Button>
        {add.error && (
          <p className="error m-0" role="alert">
            {add.error.message}
          </p>
        )}
      </form>
    </Card>
  );
}

function Field(props: { label: string; hint?: string; optional?: boolean; children: (id: string) => ReactNode }) {
  const id = useId();
  return (
    <div className="grid gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {props.label}
        {props.optional && <span className="ml-1.5 font-normal text-muted">(optional)</span>}
      </label>
      {props.children(id)}
      {props.hint && <p className="m-0 text-xs text-muted">{props.hint}</p>}
    </div>
  );
}
