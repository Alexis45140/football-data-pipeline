{{ config(
    materialized='table',
    cluster_by=['type_transfert']
) }}

-- Pas de partition sur date_transfert : le sandbox BigQuery supprime sans
-- erreur toute partition de plus de 60 jours, donc les transferts anciens.
--
-- Reconstruction complete a chaque run. Le sandbox BigQuery interdit le DML,
-- donc pas de merge incremental : l'accumulation se fait en amont, dans
-- transfers_bsd_raw que l'extraction alimente en append et que le staging
-- dedoublonne. Le CTAS relit donc tout l'historique disponible.

select
    transfer_id,
    joueur,
    club_depart,
    club_arrivee,
    montant,
    montant_publie,
    date_transfert,
    type_transfert,
    _extracted_at

from {{ ref('stg_football_transfers') }}
