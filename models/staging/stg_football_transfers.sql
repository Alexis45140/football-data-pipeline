{{ config(materialized='view') }}

with source as (

    select * from {{ source('raw_football', 'transfers_bsd_raw') }}

),

typed as (

    select
        -- Sans le club d'arrivee : la source publie parfois deux fois le meme
        -- mouvement, avec deux orthographes de ce club
        to_hex(md5(concat(
            coalesce(cast(joueur_id as string), joueur), '|',
            coalesce(date_transfert, ''), '|',
            coalesce(cast(code_type as string), ''), '|',
            coalesce(club_depart, '')
        ))) as transfer_id,
        id_source,
        joueur,
        club_depart,
        club_arrivee,
        -- La source ecrit 0 pour un transfert libre comme pour un montant inconnu
        case
            when montant > 0 then montant
            when lower(montant_publie) = 'free' then 0
        end as montant,
        montant_publie,
        -- SAFE. : une date hors format donne un null, elle ne plante pas le run
        safe.parse_timestamp('%Y-%m-%d', date_transfert) as date_transfert,
        -- La source ne documente pas ses codes : sens deduit des parcours de
        -- joueurs (un 1 suivi du 2 inverse = pret puis retour)
        case code_type
            when 1 then 'on loan'
            when 2 then 'end of loan'
            when 3 then 'contract'
            when 4 then 'released'
            when 6 then 'released'
            else 'other'
        end as type_transfert,
        _extracted_at

    from source

),

-- Le meme transfert revient a chaque run tant qu'il est dans la fenetre de l'API
deduplicated as (

    select * except (rn, id_source)
    from (
        select
            *,
            row_number() over (
                partition by transfer_id
                order by _extracted_at desc, montant desc nulls last, id_source
            ) as rn
        from typed
    )
    where rn = 1

)

select * from deduplicated
