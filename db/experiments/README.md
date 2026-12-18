# psql scripts for Steps 1, 5, 6, 7
Run with:  docker compose exec -T db psql -U hotel -d hotel -f /dev/stdin < db/experiments/<file>.sql
(Steps 5 and 6 need two terminals: open `docker compose exec db psql -U hotel -d hotel` twice and paste A and B.)
