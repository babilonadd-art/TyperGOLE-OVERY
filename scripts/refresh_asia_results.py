"""Refresh and persist the rolling 60-day Asian football results database."""
import bot


def main():
    rows = bot.refresh_asia_results_database()
    print(f"Asia database refresh complete: {len(rows)} completed matches stored.")


if __name__ == "__main__":
    main()
