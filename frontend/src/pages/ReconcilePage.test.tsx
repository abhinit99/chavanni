import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ReconcilePage } from "./ReconcilePage";

describe("ReconcilePage empty state", () => {
  it("says nothing has been checked yet and never looks green", () => {
    const { container } = render(
      <ReconcilePage rows={[]} privacy={false} onFixOpeningLot={() => {}} />
    );
    expect(screen.getAllByText("Nothing checked yet").length).toBeGreaterThan(0);
    expect(screen.queryByText("All statements match")).toBeNull();
    expect(container.innerHTML).not.toContain("text-gain");
    expect(screen.getByText(/Statement closing balances will be compared here/)).toBeTruthy();
  });

  it("renders Transcribed by an agent badge on agent-submitted statement snapshots", () => {
    render(
      <ReconcilePage
        rows={[
          {
            account_id: 1,
            account_label: "Parag Parikh · FOLIO-1",
            owner_pan: "ABCDE1234F",
            instrument_id: 10,
            instrument_name: "PPFAS Flexi Cap",
            isin: "INF879O01027",
            as_of: new Date(2025, 2, 31).toISOString().slice(0, 10),
            source_kind: "statement_v1",
            reported_units: "50.0000",
            computed_units: "50.0000",
            diff_units: "0.0000",
            reported_value: "4100.00",
            status: "match",
            scope: "account",
            breakdown: [],
            note: "",
            transcribed_by_agent: true,
            quality: {
              state: "complete",
              label: "Complete",
              note: null,
              link_path: null,
              reasons: [],
            },
          },
        ]}
        privacy={false}
        onFixOpeningLot={() => {}}
      />
    );
    expect(within(screen.getByRole("table")).getByText("Transcribed by an agent")).toBeTruthy();
    expect(within(screen.getByTestId("reconcile-cards")).getByText("Transcribed by an agent")).toBeTruthy();
  });

  it("shows the note about a broker that may be counted twice without opening Details", () => {
    const hint =
      "May be counted twice: Zerodha · A (10 units) is marked as settling in a demat that isn't in Chavanni.";
    const row = {
      account_id: 1,
      account_label: "CDSL · 1208160011111111",
      owner_pan: "ABCDE1234F",
      instrument_id: 10,
      instrument_name: "HDFC Bank Ltd",
      isin: "INE040A01034",
      as_of: new Date(2025, 2, 31).toISOString().slice(0, 10),
      source_kind: "cas_cdsl",
      reported_units: "12.0000",
      computed_units: "12.0000",
      diff_units: "0.0000",
      reported_value: "1200.00",
      status: "match",
      scope: "pan",
      breakdown: [],
      note: "",
      transcribed_by_agent: false,
      quality: { state: "complete", label: "Complete", note: null, link_path: null, reasons: [] },
    };
    const page = (outside_broker_hint: string | null) => (
      <ReconcilePage
        rows={[{ ...row, outside_broker_hint } as never]}
        privacy={false}
        onFixOpeningLot={() => {}}
      />
    );
    const { rerender } = render(page(hint));
    for (const layout of [screen.getByRole("table"), screen.getByTestId("reconcile-cards")]) {
      const note = within(layout).getByRole("note");
      expect(note.textContent).toBe(hint);
      expect(note.closest("details")).toBeNull();
    }
    expect(screen.getByText("All statements match")).toBeTruthy();
    rerender(page(null));
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("ReconcilePage on a phone", () => {
  const balance = (over: Record<string, unknown>) =>
    ({
      account_id: 1,
      account_label: "Zerodha · ZRD-1",
      owner_pan: null,
      instrument_id: 10,
      instrument_name: "HDFC Bank Ltd",
      isin: "INE040A01034",
      as_of: new Date(2025, 2, 31).toISOString().slice(0, 10),
      source_kind: "cas_cdsl",
      reported_units: "12.0000",
      computed_units: "12.0000",
      diff_units: "0.0000",
      reported_value: "1200.00",
      status: "match",
      scope: "account",
      breakdown: [],
      note: "",
      transcribed_by_agent: false,
      quality: { state: "complete", label: "Complete", note: null, link_path: null, reasons: [] },
      ...over,
    }) as never;
  const cards = (rows: never[], onFix = vi.fn()) => {
    render(<ReconcilePage rows={rows} privacy={false} onFixOpeningLot={onFix} />);
    return within(screen.getByTestId("reconcile-cards")).getAllByRole("article");
  };

  it("shows a mismatch's difference, both figures and its fix without opening the row", () => {
    const row = balance({ computed_units: "9.5000", diff_units: "-2.5000", status: "mismatch" });
    const onFix = vi.fn();
    const [card] = cards([row], onFix);
    const summary = card.querySelector("summary")!;
    expect(summary.textContent).toContain("▼ −2.5 units");
    expect(summary.textContent).toContain("Statement 12 · Computed 9.5");
    const fix = within(card).getByRole("button", { name: /Inspect \/ fix/ });
    expect(fix.closest("details")).toBeNull();
    fireEvent.click(fix);
    expect(onFix).toHaveBeenCalledWith(row);
  });

  it("offers no fix for a match or a row that can't be compared", () => {
    const [match, compare] = cards([
      balance({ reported_units: "1.0000", computed_units: "1.0000", reported_value: null }),
      balance({ instrument_id: 11, computed_units: "9.0000", diff_units: "-3.0000", status: "can't compare" }),
    ]);
    expect(match.querySelector("summary")!.textContent).toContain("1 unit");
    expect(match.querySelector("summary")!.textContent).not.toContain("1 units");
    expect(match.textContent).toContain("Statement value —");
    const summary = compare.querySelector("summary")!.textContent;
    expect(summary).toContain("Can't compare");
    expect(summary).toContain("Statement 12 · Computed 9");
    expect(summary).not.toContain("−3");
    for (const card of [match, compare]) expect(within(card).queryByRole("button")).toBeNull();
  });
});
