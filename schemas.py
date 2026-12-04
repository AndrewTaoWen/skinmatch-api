"""Response models. They drive the OpenAPI schema at /docs and validate every response.

Field descriptions here are the reference documentation; docs/products.md explains them with examples.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Source = Literal["openbeautyfacts", "openfda", "ca_cscp"]
EuStatus = Literal["prohibited", "prohibited_conditional", "restricted", "colorant", "preservative", "uv_filter"]


# --------------------------------------------------------------------------- shared

class EuRegulation(BaseModel):
    """One entry of the EU Cosmetics Regulation (EC) 1223/2009 annexes that names this ingredient."""

    annex: Literal["II", "III", "IV", "V", "VI"] = Field(description="II prohibited, III restricted, IV colorants, V preservatives, VI UV filters")
    status: EuStatus = Field(description="'prohibited_conditional' = Annex II entry that bans only some form, purity or use")
    reference_number: str | None = Field(description="Entry number within the annex, e.g. '1a'")
    substance: str | None = Field(description="Chemical name of the annex entry; read it, entries can cover groups or mixtures")
    product_type: str | None = Field(description="Product types / body parts the entry applies to")
    max_concentration: str | None = Field(description="Maximum concentration in the ready-for-use product, as written in the annex")
    other_conditions: str | None = None
    warnings: str | None = Field(description="Conditions of use and warnings that must be printed on the label")
    cmr: str | None = Field(description="Carcinogenic / mutagenic / reprotoxic category, when given")
    matched_by: Literal["name", "cas"] = Field(description="How the entry was linked to the ingredient")


class Error(BaseModel):
    class Detail(BaseModel):
        code: Literal["bad_request", "unauthorized", "not_found", "invalid_request", "error"]
        message: str

    error: Detail


# --------------------------------------------------------------------------- products

class IngredientRef(BaseModel):
    """The dictionary ingredient a label item resolved to."""

    id: str = Field(description="Ingredient id, usable in /v1/ingredients/{id} and the has_/without_ingredient filters", examples=["niacinamide"])
    inci_name: str = Field(examples=["NIACINAMIDE"])
    functions: list[str] = Field(description="CosIng functions, e.g. humectant, skin-conditioning")
    eu_status: list[EuStatus] = Field(description="Every EU annex status of this ingredient; empty = not listed in Annexes II-VI")
    verified: bool = Field(description="true = from the CosIng-derived dictionary; false = a frequent label name not in it ('label-*' id)")


class ProductIngredient(BaseModel):
    """One item of the on-label ingredient list, in label order."""

    position: int = Field(description="1-based position on the label")
    text: str = Field(description="The item exactly as written on the label", examples=["Aqua (Water)"])
    may_contain: bool = Field(description="Listed after a 'may contain' / '[+/-]' marker (shade-dependent colorants)")
    kind: Literal["active", "inactive"] | None = Field(description="US drug labels only: active (with strength) or inactive; null otherwise")
    ingredient: IngredientRef | None = Field(description="null when the item could not be matched to the dictionary")


class ReportedChemical(BaseModel):
    """California CSCP only: a hazardous chemical the maker reported. Not a full ingredient list."""

    chemical: str = Field(examples=["Titanium dioxide"])
    cas: str | None = Field(examples=["13463-67-7"])
    ingredient_id: str | None = Field(description="Matching dictionary ingredient, when found")
    reported_at: str | None = Field(description="Date first reported, MM/DD/YYYY")
    removed_at: str | None = Field(description="Date the maker reported removing it from the product")


class ProductSummary(BaseModel):
    """Compact product, returned by search and list endpoints."""

    id: str = Field(description="Barcode as published (Open Beauty Facts, openFDA with a UPC), or 'fda-<set id>' / 'ca-<CDPH id>'",
                    examples=["3606000537422"])
    name: str = Field(examples=["Moisturizing cream"])
    brand: str | None = Field(examples=["CeraVe"])
    company: str | None = Field(description="Manufacturer / labeler (openFDA, California); null for Open Beauty Facts")
    source: Source = Field(description="Where the record came from")
    quantity: str | None = Field(examples=["454 g"])
    image_url: str | None = Field(description="Front image, 400px, Open Beauty Facts CDN (CC BY-SA)")
    categories: list[str] = Field(description="Lowercase tags; filter with ?category=", examples=[["face", "facial-creams"]])
    ingredient_count: int = Field(description="Number of items on the ingredient list; 0 = no list")
    discontinued: bool = Field(description="California CSCP: the maker reported the product discontinued")


class Product(ProductSummary):
    """Full product, returned by get, barcode and batch endpoints."""

    barcodes: list[str] = Field(description="Every GTIN of the product as 13 digits (a 12-digit UPC-A gains a leading 0)")
    lang: str | None = Field(description="Language of the label text")
    countries: list[str] = Field(description="Countries where sold, lowercase tags", examples=[["france", "united-states"]])
    labels: list[str] = Field(description="Claims and certifications, e.g. vegan, cruelty-free (Open Beauty Facts)")
    ingredients_text: str | None = Field(description="Raw ingredient text as captured; US drug labels read 'Active: ... Inactive: ...'")
    ingredients: list[ProductIngredient]
    ingredient_match_rate: float | None = Field(description="Share of label items matched to the dictionary; null without a list")
    eu_flags: dict[EuStatus, list[str]] = Field(
        description="EU status -> ids of this product's ingredients with that status",
        examples=[{"preservative": ["phenoxyethanol"], "restricted": ["linalool"]}],
    )
    reported_chemicals: list[ReportedChemical] = Field(description="California CSCP only; empty for other sources")
    last_modified: int | None = Field(description="Unix time the source record last changed")
    sources: list[Source] = Field(description="Every source that contributed (an FDA label can enrich an Open Beauty Facts product)")
    source_urls: dict[str, str | None] = Field(description="Source -> page for this product (Open Beauty Facts page, DailyMed label, ...)")


class ProductSearchResponse(BaseModel):
    data: list[ProductSummary]


class ProductPage(BaseModel):
    data: list[ProductSummary]
    next_cursor: int | None = Field(description="Pass as ?cursor= for the next page; null on the last page")


class BatchResponse(BaseModel):
    data: list[Product] = Field(description="Found products, in request order")
    not_found: list[str] = Field(description="Requested ids with no product")


# --------------------------------------------------------------------------- ingredients

class IngredientSummary(BaseModel):
    id: str = Field(examples=["glycerin"])
    inci_name: str = Field(examples=["GLYCERIN"])
    functions: list[str]
    cas: str | None
    product_count: int = Field(description="Products in the catalog that list it")
    verified: bool = Field(description="false = a frequent label name not in the CosIng-derived dictionary")


class Ingredient(IngredientSummary):
    cosing_ref: str | None = Field(description="EU CosIng substance reference number")
    einecs: str | None = Field(description="EC / EINECS number")
    inn_name: str | None = Field(description="International non-proprietary name")
    description: str | None
    restriction: str | None = Field(description="Restriction note carried in the dictionary")
    wikidata: str | None
    synonyms: list[str] = Field(description="Other names and translations, all searchable")
    eu_status: list[EuStatus]
    eu_regulations: list[EuRegulation]
    source: Literal["cosing", "label"]


class IngredientSearchResponse(BaseModel):
    data: list[IngredientSummary]
