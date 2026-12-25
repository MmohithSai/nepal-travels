# Going live on DigitalOcean

About **$55 a month**: one Droplet ($24) and one managed PostgreSQL database ($30.45), both in Bangalore.
Do the steps in order. Anything in `CAPITALS` is a value you choose.

## Before you start

You need:

- A DigitalOcean account with billing set up
- A domain name, and access to its DNS settings
- Razorpay **live** keys (KYC complete) — until then, use test keys
- An email-sending account that gives you SMTP details (for example Resend, Zoho Mail or Amazon SES)
- Your real routes, stops, timings, fares and seat layouts
- The Terms and Privacy pages reviewed by a lawyer (`templates/pages/`)

## 1. Create the database

1. DigitalOcean → **Databases → Create → PostgreSQL 18**, region **Bangalore (BLR1)**, plan **1 vCPU / 2 GB**.
2. When it is ready, copy the **connection string** (starts with `postgresql://`, ends with `sslmode=require`).

## 2. Create the server

1. **Droplets → Create**: region **Bangalore**, image **Docker on Ubuntu** (Marketplace), size **2 vCPU / 4 GB**, log in with an SSH key.
2. In the database's **Settings → Trusted sources**, add the Droplet. Nothing else may connect.
3. **Networking → Firewalls**: allow inbound 22 (your IP only), 80 and 443. Attach it to the Droplet.

## 3. Point the domain

Add an `A` record for your domain to the Droplet's IP address. Wait until `ping YOURDOMAIN` shows that IP.

## 4. Put the app on the server

```bash
ssh root@DROPLET_IP
git clone YOUR_REPOSITORY_URL app && cd app
cp .env.example .env && nano .env
```

Set these in `.env` (delete the `DEV_PASSWORD` line):

```
DEBUG=0
SECRET_KEY=           # run: python3 -c "import secrets; print(secrets.token_urlsafe(48))"
DOMAIN=YOURDOMAIN
SITE_URL=https://YOURDOMAIN
ALLOWED_HOSTS=YOURDOMAIN
SITE_NAME=Your Company Name
DATABASE_URL=         # the connection string from step 1
RAZORPAY_KEY_ID=      RAZORPAY_KEY_SECRET=
RAZORPAY_WEBHOOK_SECRET=   # run the same python3 command again; never a word you made up
ALLOW_TEST_PAYMENTS=1      # only while you still use Razorpay TEST keys (step 7); delete it after
EMAIL_HOST=           EMAIL_HOST_USER=          EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL=tickets@YOURDOMAIN
SUPPORT_EMAIL=        SUPPORT_PHONE=
CLIENT_IP_HEADER=HTTP_X_FORWARDED_FOR
```

Start it:

```bash
docker compose -f deploy/compose.prod.yaml up -d --build
```

Open `https://YOURDOMAIN`. The security certificate is issued automatically within a minute.

## 5. First admin and two-step login

```bash
docker compose -f deploy/compose.prod.yaml exec web python manage.py createsuperuser
docker compose -f deploy/compose.prod.yaml exec web python manage.py totp YOUR_USERNAME
```

The second command prints a key. Add it to Google Authenticator or Authy. The back office at `/admin/` asks for
that app's 6-digit code at every login. Run `totp` again for every counter clerk and every agent you create:
nobody can use the sales desk without it. Five wrong passwords lock a username for 15 minutes.

Give clerks only the permissions they need (Admin → Users). Keep **Refunds, Payments and Seat claims** for the
owner: a refund row added there is paid out automatically.

## 6. Enter your real data

In `/admin/`, in this order: **Stops → Seat layouts → Buses → Routes** (with their stops and minutes from start)
**→ Schedules → Cancellation rules**. Then on the Schedules list choose **Create trips for the next 60 days now**.
To see an example first, run `python manage.py seed` on your own computer, not on the live server.

Mark a stop "can board" only on the side of the border the bus starts from, and "can drop" only on the other side.
The site refuses to sell a ticket that stays inside one country in any case.

## 7. Razorpay

1. Razorpay dashboard → **Settings → Webhooks → Add**: URL `https://YOURDOMAIN/webhooks/razorpay/`, the secret you
   generated for `RAZORPAY_WEBHOOK_SECRET`, events **payment.captured, payment.authorized,
   order.paid, refund.processed, refund.failed**.
2. **Settings → Payment capture**: automatic.
3. With **test** keys still in place, book a seat with a Razorpay test card, download the ticket, cancel it, and see
   the refund appear in the Razorpay test dashboard. Watch that the Razorpay payment window opens and completes:
   the site's security header limits which outside addresses may load, and this is the first time it meets the
   real checkout. **Do not announce the site yet.** While test keys are in, anyone who finds it can book real
   seats with a test card.
4. Ask Razorpay in writing whether Visa/Mastercard cards issued in Nepal and charged in INR are accepted, and at
   which rate. Then try a real card from two Nepali banks.
5. **Before** swapping keys, clear out every test booking: Admin → Bookings → tick them → **Cancel with a FULL
   refund**. (After the swap, test payments can no longer be refunded.)
6. Put in the live keys, delete the `ALLOW_TEST_PAYMENTS` line, and restart:
   `docker compose -f deploy/compose.prod.yaml up -d`. The site refuses to start with test keys once that line is gone.

## 8. Before the first real customer

- [ ] Email arrives: book once and check the ticket email and PDF.
- [ ] `/ops/report/` says every payment matches a ticket or refund.
- [ ] **Restore test:** in DigitalOcean, restore the database to a new cluster from a backup, check it has your data, delete it.
- [ ] Uptime alert: a free UptimeRobot check on `https://YOURDOMAIN/healthz`.
- [ ] Error alerts: create a free Sentry project and set `SENTRY_DSN` in `.env`.
- [ ] A Hindi speaker and a Nepali speaker have read the site in their language (`locale/translations.json`).
- [ ] GST rate on tickets confirmed by your CA (`GST_PERCENT` in `.env`).

## Putting Cloudflare in front (optional, free)

Move the domain's DNS to Cloudflare with the proxy on and SSL mode **Full (strict)**. Then set
`CLIENT_IP_HEADER=HTTP_CF_CONNECTING_IP` and limit the Droplet firewall's ports 80/443 to
[Cloudflare's addresses](https://www.cloudflare.com/ips/), so nobody can reach the server directly.

## Day to day

| Task | How |
|---|---|
| Update the site | `git pull && docker compose -f deploy/compose.prod.yaml up -d --build` |
| See what is happening | `docker compose -f deploy/compose.prod.yaml logs -f web worker` |
| Daily money check | `/ops/report/`, compared with the Razorpay dashboard |
| Agent pays you | Admin → Agent ledgers → Add, with a **negative** amount |
| Customer cancels a counter ticket | `/ops/report/` → **Cash refunds to hand back** → pay the cash → **Mark as paid** |
| Cancel a booking for a customer | Admin → Bookings → tick it → **Cancel with a FULL refund**; or the customer cancels from My bookings |
| Give an agent a quota | Admin → Seat claims → Add: trip, seat, status Held, "blocked for" the agent, "expires at" = release time |
| Cancel a departure | Admin → Trips → tick it → **Cancel trip and refund every booking in full** |
| Security updates | Monthly: rebuild with `--build --pull`. Urgent Django fixes within days |

## When it gets busy

Measured on a laptop: 150 requests a second with 95% of pages under 0.05 s and no errors. 5,000 visitors a day is about 2–6 a second.
Resize the Droplet first. Add a second Droplet behind a DigitalOcean load balancer when an hour offline would cost
more than a month of the extra server. No code change is needed: all state is in PostgreSQL.
