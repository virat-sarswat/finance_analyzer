import { useState } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";
import { getManualAssets, createManualAsset, updateManualAsset, deleteManualAsset } from "../api/client";
import type { ManualAsset } from "../api/client";
import { money } from "../utils";

const emptyForm = { name: "", value: "", as_of_date: new Date().toISOString().slice(0, 10), notes: "" };

export default function ManageAssets() {
  const queryClient = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ["manual-assets"], queryFn: getManualAssets });
  const [form, setForm] = useState(emptyForm);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editValue, setEditValue] = useState("");

  function invalidate() {
    queryClient.invalidateQueries({ queryKey: ["manual-assets"] });
  }

  const createMutation = useMutation({
    mutationFn: () => createManualAsset({ name: form.name, value: Number(form.value), as_of_date: form.as_of_date, notes: form.notes }),
    onSuccess: () => {
      invalidate();
      setForm(emptyForm);
    },
  });

  const updateMutation = useMutation({
    mutationFn: (asset: ManualAsset) => updateManualAsset(asset.id, { value: Number(editValue) }),
    onSuccess: () => {
      invalidate();
      setEditingId(null);
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) => deleteManualAsset(id),
    onSuccess: invalidate,
  });

  const assets = data ?? [];
  const total = assets.reduce((s, a) => s + a.value, 0);

  return (
    <div>
      <h1>Manage Assets</h1>
      <p className="empty">
        Manually-entered net-worth assets (house, car, etc.) that aren't derived from any statement -- their latest value is added
        straight into the Dashboard's Total Net Worth figure. A snapshot only: editing a value overwrites it, no history is kept.
      </p>

      <h2>Add Asset</h2>
      <div className="panel">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (form.name && form.value) createMutation.mutate();
          }}
          style={{ display: "flex", gap: "0.75rem", alignItems: "flex-end", flexWrap: "wrap" }}
        >
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Name</div>
            <input type="text" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} placeholder="e.g. House" required />
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Value</div>
            <input type="number" step="0.01" value={form.value} onChange={(e) => setForm((f) => ({ ...f, value: e.target.value }))} placeholder="0.00" required />
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>As of</div>
            <input type="date" value={form.as_of_date} onChange={(e) => setForm((f) => ({ ...f, as_of_date: e.target.value }))} />
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Notes</div>
            <input type="text" value={form.notes} onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))} placeholder="optional" />
          </div>
          <button type="submit" disabled={createMutation.isPending || !form.name || !form.value}>
            {createMutation.isPending ? "Adding..." : "Add Asset"}
          </button>
        </form>
        {createMutation.isError && <p className="bad" style={{ marginTop: "0.5rem" }}>Could not add asset -- check MongoDB is running.</p>}
      </div>

      <h2 style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span>Your Assets</span>
        <span className="empty" style={{ fontSize: "0.9rem" }}>
          Total: <span style={{ fontWeight: 600 }}>{money(total)}</span>
        </span>
      </h2>
      <div className="panel">
        {isLoading ? (
          <p className="empty">Loading...</p>
        ) : assets.length === 0 ? (
          <p className="empty">No manual assets yet -- add one above.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Value</th>
                <th>As of</th>
                <th>Notes</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {assets.map((a) => (
                <tr key={a.id}>
                  <td>{a.name}</td>
                  <td>
                    {editingId === a.id ? (
                      <input
                        type="number"
                        step="0.01"
                        value={editValue}
                        onChange={(e) => setEditValue(e.target.value)}
                        style={{ width: "8rem" }}
                        autoFocus
                      />
                    ) : (
                      money(a.value)
                    )}
                  </td>
                  <td className="empty">{a.as_of_date}</td>
                  <td className="empty">{a.notes}</td>
                  <td style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                    {editingId === a.id ? (
                      <>
                        <button
                          className="secondary"
                          onClick={() => updateMutation.mutate(a)}
                          disabled={updateMutation.isPending || !editValue}
                          style={{ marginRight: "0.5rem" }}
                        >
                          Save
                        </button>
                        <button className="secondary" onClick={() => setEditingId(null)}>Cancel</button>
                      </>
                    ) : (
                      <>
                        <button
                          className="secondary"
                          onClick={() => {
                            setEditingId(a.id);
                            setEditValue(String(a.value));
                          }}
                          style={{ marginRight: "0.5rem" }}
                        >
                          Edit
                        </button>
                        <button className="secondary" onClick={() => deleteMutation.mutate(a.id)} disabled={deleteMutation.isPending}>
                          Delete
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
