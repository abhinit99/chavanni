import React from "react";
import type { components } from "../../api/schema";
import { Money } from "../money/Money";
import { hidesEventUnitsAndPrice, showsEventAmount } from "../../lib/holdingsPanel";
import type { OverviewNavigate } from "../../lib/overview";
import { Badge, Button, Card, type Tone } from "../ui";
import { formatUnits, unitsText } from "../../lib/units";
import { eventTypeLabel } from "../../lib/labels";
import { formatDayMonth } from "../../lib/istDate";

/** The same colours the ledger has always used for event types: buys gain, sells loss, income gold. */
function eventTypeTone(eventType: string): Tone {
  const t = eventType.toUpperCase();
  if (t === "BUY" || t === "SWITCH_IN" || t === "OPENING_LOT" || t === "SGB_ISSUE" || t === "RSU_VEST") return "gain";
  if (t === "SELL" || t === "SWITCH_OUT" || t === "REDEMPTION") return "loss";
  if (t === "DIVIDEND" || t === "DIVIDEND_REINVEST" || t === "INTEREST") return "highlight";
  return "neutral";
}

type OverviewResponse = components["schemas"]["OverviewResponse"];

export const OverviewRecentActivity: React.FC<{
  data: OverviewResponse;
  privacy: boolean;
  onNavigate: OverviewNavigate;
}> = ({ data, privacy, onNavigate }) => (
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold tracking-tight">Recent activity</h2>
              <Button variant="link" size="sm" onClick={() => onNavigate("holdings")}>
                Open full ledger →
              </Button>
            </div>
            {/* A phone has no room for six columns: the name and amount, then the rest in one line. */}
            <div className="md:hidden">
              <Card className="divide-y divide-rule" data-testid="recent-activity-cards">
                {data.recent_events.map((ev) => (
                  <button
                    key={ev.id}
                    type="button"
                    onClick={() => onNavigate("holdings", { instrumentId: ev.instrument_id })}
                    className="block w-full px-3 py-2.5 text-left text-sm motion-colors hover:bg-surface-hover"
                  >
                    <span className="flex items-start justify-between gap-3 font-semibold">
                      <span className="min-w-0 break-words">{ev.instrument_name}</span>
                      <span className="shrink-0 tabular-nums">
                        {showsEventAmount(ev) ? (
                          <Money value={ev.amount} privacy={privacy} currency={ev.currency} />
                        ) : (
                          <span className="text-ink-muted">—</span>
                        )}
                      </span>
                    </span>{" "}
                    <span className="mt-0.5 flex items-start justify-between gap-3 text-xs text-ink-muted">
                      <span className="min-w-0 break-words">
                        {eventTypeLabel(ev.event_type)} · {formatDayMonth(ev.trade_date)} · {ev.account_label}
                      </span>{" "}
                      {!hidesEventUnitsAndPrice(ev) && (
                        <span className="shrink-0 tabular-nums">{unitsText(ev.quantity)}</span>
                      )}
                    </span>
                    {ev.statement_note && (
                      <span className="mt-0.5 block text-xs text-ink-muted leading-snug">
                        {ev.statement_note}
                      </span>
                    )}
                  </button>
                ))}
              </Card>
            </div>
            <Card className="hidden md:block overflow-x-auto" tabIndex={0}>
              <table className="cv-ledger-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Type</th>
                    <th>Instrument</th>
                    <th>Account</th>
                    <th className="num">Units</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {data.recent_events.map((ev) => (
                    <tr
                      key={ev.id}
                      onClick={() => onNavigate("holdings", { instrumentId: ev.instrument_id })}
                      className="cursor-pointer"
                    >
                      <td className="font-mono-figure text-sm whitespace-nowrap">
                        {ev.trade_date}
                      </td>
                      <td>
                        <Badge tone={eventTypeTone(ev.event_type)} mono caps>
                          {eventTypeLabel(ev.event_type)}
                        </Badge>
                      </td>
                      <td className="font-semibold max-w-[240px] truncate">{ev.instrument_name}</td>
                      <td className="text-ink-muted text-sm whitespace-nowrap">
                        {ev.account_label}
                      </td>
                      <td className="num">
                        <span className="inline-flex flex-col items-end">
                          <span>
                            {hidesEventUnitsAndPrice(ev) ? "—" : formatUnits(ev.quantity, 3)}
                          </span>
                          {ev.statement_note && (
                            <span className="text-2xs text-ink-muted text-right max-w-[180px] whitespace-normal leading-tight">
                              {ev.statement_note}
                            </span>
                          )}
                        </span>
                      </td>
                      <td className="num">
                        {showsEventAmount(ev) ? (
                          <Money value={ev.amount} privacy={privacy} currency={ev.currency} />
                        ) : (
                          <span className="text-ink-muted">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </section>
  );
