# India–Nepal bus booking

One Django app, one PostgreSQL database, one background worker.

## Run it on your computer

Needs Docker Desktop running.

```
copy .env.example .env
docker compose up -d
docker compose exec web python manage.py seed
```

- Customer site: http://localhost:8000
- Sales desk (counter and agents): http://localhost:8000/ops/
- Back office: http://localhost:8000/admin/
- Logins `admin`, `counter1`, `agent1`; the password is `DEV_PASSWORD` in `.env`
  (five wrong passwords lock a username for 15 minutes)
- Emails (tickets, login codes) are printed in `docker compose logs worker web`

With no Razorpay keys in `.env`, the payment page shows a "simulate payment" button. Add your **test** keys
(`rzp_test_…`) to use the real Razorpay checkout.

## Check it

```
docker compose exec web python manage.py test     # seat, payment, refund, agent and page-flow tests
python scripts/loadtest.py http://localhost:8001   # see the note at the top of the file
```

## Where things are

| | |
|---|---|
| `bookings/services.py` | The only code that changes seats, bookings and money |
| `bookings/gateway.py` | Razorpay |
| `bookings/management/commands/run_worker.py` | Emails, hold expiry, payment checks, refunds, trip creation |
| `trips/models.py` | Stops, routes, seat layouts, buses, schedules, trips |
| `ops/views.py` | Counter, agents, manifest, daily money check |
| `locale/translations.json` | Hindi and Nepali text (see `scripts/fill_po.py`) |
| `deploy/LAUNCH.md` | Going live on DigitalOcean |
