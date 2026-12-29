"""Printable Phase 3 demo: tomorrow's schedule, waiting-list offers, and decision reasons."""

from __future__ import annotations

from voice_agent.scheduling import InMemorySchedulingRepository, SchedulingEngine


def run_demo(service_date: str = "2026-12-30") -> None:
    repo = InMemorySchedulingRepository(seed_mock_data=True)
    engine = SchedulingEngine(repo)

    print(f"=== TECHNICIAN-WISE SCHEDULE ({service_date}) ===")
    for tid, slots in engine.build_technician_schedule(service_date).items():
        print(f"\n{tid}:")
        for s in slots:
            if s["status"] == "OPEN":
                print(f"  {s['slot_code']} ({s['time_window']}) | OPEN")
            else:
                print(
                    f"  {s['slot_code']} ({s['time_window']}) | {s['status']} | "
                    f"{s['visit_id']} | {s['customer_name']} | {s['appliance_type']} | "
                    f"{s['service_zone']}"
                )

    print("\n=== WAITING LIST ALLOCATION (OFFERS ONLY — NOT CONFIRMED) ===")
    for r in engine.process_waiting_list(service_date):
        print(
            f"  {r['waiting_id']} ({r['priority']}, {r['customer_name']}) -> "
            f"{r['status']} | {r['decision'].reason}"
        )

    print("\n=== SAMPLE DECISIONS & ONE-LINE REASONS ===")
    d1 = engine.confirm_visit("VISIT-002")
    print(f"  Confirm: {d1.action.value} | {d1.reason}")

    d2 = engine.reschedule_visit("VISIT-005", target_date=service_date, preferred_slot_code="SLOT_2")
    print(f"  Reschedule (full): {d2['decision'].action.value} | {d2['decision'].reason}")

    d3 = engine.cancel_and_release_slot("VISIT-001")
    print(f"  Cancel: {d3.action.value} | {d3.reason}")


if __name__ == "__main__":
    run_demo()
