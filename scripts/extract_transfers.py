"""Extraction des transferts depuis l'API Bzzoiro vers la table brute BigQuery."""

import argparse
import json
import logging
import os
import sys
import time
from datetime import UTC, datetime

import pandas as pd
import requests
from dotenv import load_dotenv
from google.cloud import bigquery

load_dotenv()

API_URL = "https://sports.bzzoiro.com/api/v2/transfers/"
PAGE_SIZE = 100

# Deux flux, du plus recent au plus ancien. Hors mercato, presque aucun
# mouvement recent ne porte de montant : les payants se lisent a part.
FLUX = {
    "mouvements": {},
    "payants": {"has_fee": "true"},
}

RAW_SCHEMA = [
    bigquery.SchemaField("id_source", "INT64"),
    bigquery.SchemaField("joueur_id", "INT64"),
    bigquery.SchemaField("joueur", "STRING"),
    bigquery.SchemaField("club_depart", "STRING"),
    bigquery.SchemaField("club_arrivee", "STRING"),
    bigquery.SchemaField("montant", "FLOAT64"),
    bigquery.SchemaField("montant_publie", "STRING"),
    bigquery.SchemaField("date_transfert", "STRING"),
    bigquery.SchemaField("code_type", "INT64"),
    bigquery.SchemaField("_extracted_at", "TIMESTAMP"),
]

log = logging.getLogger("extract")


def read_transfers(payload, page):
    """Liste des transferts d'une reponse 200, ou une erreur qui montre le recu.

    Un 200 ne garantit pas le contenu : la source precedente repondait 200 avec
    un message d'echec, et une liste absente passait pour une page vide.
    """
    transfers = payload.get("results") if isinstance(payload, dict) else None

    if not isinstance(transfers, list):
        recu = json.dumps(payload, ensure_ascii=False)[:500]
        raise TypeError(f"{page}: reponse 200 sans liste de transferts : {recu}")

    return transfers


def fetch_page(session, page, params, max_retries=3):
    """Une page de l'API. Retry sur 429 et 5xx, le reste remonte."""
    for attempt in range(1, max_retries + 1):
        response = session.get(API_URL, params=params, timeout=60)

        if response.status_code == 200:
            return read_transfers(response.json(), page)

        if response.status_code == 429 or response.status_code >= 500:
            wait = 2 ** attempt
            log.warning("%s: HTTP %s, retry dans %ss", page, response.status_code, wait)
            time.sleep(wait)
            continue

        response.raise_for_status()

    raise RuntimeError(f"{page}: abandon apres {max_retries} tentatives")


def parse_transfer(raw):
    """Champs a plat, valeurs telles que publiees : l'interpretation est en staging."""
    joueur = raw.get("player") or {}

    return {
        "id_source": raw.get("id"),
        "joueur_id": joueur.get("id"),
        "joueur": joueur.get("name"),
        "club_depart": raw.get("from_team_name"),
        "club_arrivee": raw.get("to_team_name"),
        "montant": raw.get("fee_eur"),
        "montant_publie": raw.get("fee_description"),
        "date_transfert": raw.get("transfer_date"),
        "code_type": raw.get("transfer_type"),
    }


def extract(total_pages):
    session = requests.Session()
    session.headers["Authorization"] = f"Token {os.environ['BSD_API_KEY'].strip()}"

    rows = []
    for flux, filtres in FLUX.items():
        avant = len(rows)
        for page in range(1, total_pages + 1):
            params = {"limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE, **filtres}
            transfers = fetch_page(session, f"{flux} page {page}", params)
            log.info("%s page %s: %s transferts", flux, page, len(transfers))
            rows.extend(parse_transfer(t) for t in transfers)

        if len(rows) == avant:
            raise RuntimeError(f"flux {flux} vide")

    # dtype object : un identifiant absent ne transforme pas la colonne en flottants
    df = pd.DataFrame(rows, dtype=object)

    sans_joueur = df["joueur"].isna()
    if sans_joueur.any():
        log.info("%s lignes sans joueur ecartees", sans_joueur.sum())
        df = df[~sans_joueur]

    # Un transfert payant recent est dans les deux flux.
    before = len(df)
    df = df.drop_duplicates(subset=["id_source"])
    if len(df) < before:
        log.info("%s doublons intra-batch supprimes", before - len(df))

    return df.assign(_extracted_at=datetime.now(UTC).isoformat())


def load_to_bigquery(df, project, dataset, table):
    client = bigquery.Client(project=project)
    table_id = f"{project}.{dataset}.{table}"

    client.create_dataset(f"{project}.{dataset}", exists_ok=True)

    job_config = bigquery.LoadJobConfig(
        schema=RAW_SCHEMA,
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        time_partitioning=bigquery.TimePartitioning(field="_extracted_at"),
    )
    job = client.load_table_from_json(df.to_dict("records"), table_id, job_config=job_config)
    job.result()

    log.info("%s lignes chargees dans %s", len(df), table_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=int(os.getenv("EXTRACT_PAGES", "5")),
                        help="pages de 100 transferts a lire dans chaque flux")
    parser.add_argument("--dry-run", action="store_true", help="extrait sans charger dans BigQuery")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    df = extract(args.pages)
    if df.empty:
        log.error("aucune donnee recuperee")
        sys.exit(1)

    log.info("%s transferts extraits", len(df))

    if args.dry_run:
        print(df.head().to_string(index=False))
        return

    load_to_bigquery(
        df,
        project=os.environ["GCP_PROJECT"],
        dataset=os.getenv("BQ_DATASET", "football_data"),
        table=os.getenv("BQ_RAW_TABLE", "transfers_bsd_raw"),
    )


if __name__ == "__main__":
    main()
