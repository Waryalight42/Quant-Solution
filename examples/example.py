from quant_solution.acquisition.pipeline import Catalogue

catalogue = Catalogue()
catalogue.ingest(
    "openalex",
    "orchard",
    {
        "results": [
            {"id": "W1", "title": "Clockwork orchards", "doi": "https://doi.org/10.99999/FRUIT"}
        ]
    },
)
catalogue.ingest(
    "crossref",
    "orchard",
    {"message": {"items": [{"DOI": "10.99999/fruit", "title": ["Clockwork orchards"]}]}},
)
print(f"{len(catalogue.records)} observations, {len(catalogue.groups())} DOI group")
