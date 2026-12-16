import ast
import json
from typing import Any, Optional, Union
from rdflib import BNode, Graph, Literal, Namespace, RDF, URIRef, XSD
from rdflib.namespace._DCTERMS import DCTERMS as DCT
from ckan.plugins.toolkit import asbool, config, get_action
from ckanext.dcat.profiles.croissant import (
    CROISSANT_FIELD_TYPES as BASE_FIELD_TYPES,
    CleanedURIRef,
    CroissantProfile,
    JSONLD_CONTEXT,
)
from ckanext.dcat.utils import resource_uri
from ckanext.scheming.helpers import scheming_get_preset

JSONLD_CONTEXT["name"] = {"@container": "@language"}
JSONLD_CONTEXT["description"] = {"@container": "@language"}
JSONLD_CONTEXT["samplingRate"] = "cr:samplingRate"
JSONLD_CONTEXT["equivalentProperty"] = "cr:equivalentProperty"
JSONLD_CONTEXT["annotation"] = "cr:annotation"
JSONLD_CONTEXT["value"] = "cr:value"

SCHEMA = Namespace("https://schema.org/")
CR = Namespace("http://mlcommons.org/croissant/")

CROISSANT_FIELD_TYPES = {
    **BASE_FIELD_TYPES,
    # Override timestamp to DateTime (upstream dcat maps it to Date)
    "timestamp": SCHEMA.DateTime,
    "timestamptz": SCHEMA.DateTime,
    "timestamp without time zone": SCHEMA.DateTime,
    "timestamp with time zone": SCHEMA.DateTime,
    # Missing SQL & XLoader types
    "date": SCHEMA.Date,
    "time": SCHEMA.Time,
    "timetz": SCHEMA.Time,
    "time without time zone": SCHEMA.Time,
    "time with time zone": SCHEMA.Time,
    "bool": SCHEMA.Boolean,
    "boolean": SCHEMA.Boolean,
    "int2": SCHEMA.Integer,
    "integer": SCHEMA.Integer,
    "smallint": SCHEMA.Integer,
    "bigint": SCHEMA.Integer,
    "decimal": SCHEMA.Float,
    "real": SCHEMA.Float,
    "varchar": SCHEMA.Text,
    "character varying": SCHEMA.Text,
    "char": SCHEMA.Text,
    "bpchar": SCHEMA.Text,
    # ckanext-recombinant datastore_type keys
    "year": SCHEMA.Integer,
    "month": SCHEMA.Integer,
    "money": SCHEMA.Float,
}


class CanadaCroissantProfile(CroissantProfile):
    """Map bilingual ckanext-fluent and custom scheming fields to
    MLCroissant 1.1 compliant JSON-LD."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)

        orig_serialize = self.g.serialize

        def custom_serialize(*s_args: Any, **s_kwargs: Any) -> Any:
            result = orig_serialize(*s_args, **s_kwargs)
            if isinstance(result, bytes):
                result = result.decode("utf-8")
            if isinstance(result, str) and '"@context"' in result:
                data = json.loads(result)
                data = self._normalize_croissant_jsonld(data)
                return json.dumps(data, indent=4, ensure_ascii=False)
            return result

        self.g.serialize = custom_serialize

    def _normalize_croissant_jsonld(self, node: Any) -> Any:
        """
         - unwraps non-language-tagged @value/@type literals into strings
         - preserves @language tags on properties like issueNumber/keywords
        """
        if isinstance(node, dict):
            if (
                "@value" in node
                and "@language" not in node
                and set(node.keys()) <= {"@value", "@type"}
            ):
                return node["@value"]
            return {
                k: self._normalize_croissant_jsonld(v)
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [
                self._normalize_croissant_jsonld(item)
                for item in node
            ]
        return node

    def _add_bilingual_triples(
        self,
        g: Graph,
        subject: Union[URIRef, BNode],
        predicate: URIRef,
        value: object,
        replace: bool = True,
    ) -> None:
        """Emit separate @en and @fr RDF literals for a bilingual
        string or list field."""
        if not isinstance(value, dict):
            return

        values_by_lang = {
            "en": value.get("en") or value.get("en-t-fr"),
            "fr": value.get("fr") or value.get("fr-t-en"),
        }

        triples = []
        for lang, raw in values_by_lang.items():
            if not raw:
                continue
            items = raw if isinstance(raw, list) else [raw]
            for item in items:
                if isinstance(item, str) and item.strip():
                    triples.append((subject, predicate,
                                    Literal(item.strip(), lang=lang)))

        if not triples:
            return
        if replace:
            g.remove((subject, predicate, None))
        for triple in triples:
            g.add(triple)

    def graph_from_dataset(
            self,
            dataset_dict: dict[str, Any],
            dataset_ref: Union[URIRef, BNode],
    ) -> None:
        org_slug = (dataset_dict.get("organization") or {}).get("name")

        super().graph_from_dataset(dataset_dict, dataset_ref)
        g = self.g

        # Croissant 1.1 for multilingual name & description
        # https://github.com/mlcommons/croissant/blob/main/python/mlcroissant/mlcroissant/_src/tests/graphs/1.1/multilingual_fields/metadata.json
        g.remove((dataset_ref, DCT.conformsTo, None))
        g.add((dataset_ref, DCT.conformsTo,
               Literal("http://mlcommons.org/croissant/1.1")))

        # Map title_translated to SCHEMA.name (required)
        self._add_bilingual_triples(
            g, dataset_ref, SCHEMA.name,
            dataset_dict.get("title_translated"),
        )

        # Map notes_translated to SCHEMA.description (required)
        self._add_bilingual_triples(
            g, dataset_ref, SCHEMA.description,
            dataset_dict.get("notes_translated"),
        )

        # Map additional_notes to SCHEMA.disambiguatingDescription (optional)
        if dataset_dict.get("additional_notes"):
            self._add_bilingual_triples(
                g, dataset_ref, SCHEMA.disambiguatingDescription,
                dataset_dict.get("additional_notes"),
            )

        # Map keywords to SCHEMA.keywords (optional)
        keywords = dataset_dict.get("keywords")
        if keywords:
            g.remove((dataset_ref, SCHEMA.keywords, None))
            self._add_bilingual_triples(
                g, dataset_ref, SCHEMA.keywords,
                keywords
            )

        # Map organization to SCHEMA.publisher (optional)
        org = dataset_dict.get("organization") or {}
        org_id = org.get("id")
        org_title = org.get("title")

        if org_title and " | " in org_title:
            org_en, _, org_fr = org_title.partition(" | ")
            org_pub = {"en": org_en.strip(), "fr": org_fr.strip()} or {}
        else:
            org_pub = dataset_dict.get("org_title_at_publication") or {}

        pub_node = None
        if org_pub or org_title:
            g.remove((dataset_ref, SCHEMA.publisher, None))
            pub_node = CleanedURIRef(org_id) if org_id else BNode()
            g.add((pub_node, RDF.type, SCHEMA.Organization))
            self._add_bilingual_triples(g, pub_node, SCHEMA.name, org_pub)

            email = (
                dataset_dict.get("maintainer_email")
                or dataset_dict.get("author_email")
            )
            if email:
                g.remove((pub_node, SCHEMA.email, None))
                g.add((pub_node, SCHEMA.email, Literal(email)))

            site_url = (config.get("ckan.site_url") or "").rstrip("/")
            if site_url and org_slug:
                g.remove((pub_node, SCHEMA.url, None))
                g.add((pub_node, SCHEMA.url,
                       Literal(f"{site_url}/organization/{org_slug}")))

            g.add((dataset_ref, SCHEMA.publisher, pub_node))

        # Map creator to SCHEMA.creator (required), fallback to publisher
        for old_creator in list(g.objects(dataset_ref, SCHEMA.creator)):
            if old_creator != pub_node:
                g.remove((old_creator, None, None))
        g.remove((dataset_ref, SCHEMA.creator, None))

        creators = dataset_dict.get("creator")
        if isinstance(creators, str) and creators.strip():
            for person in [c for c in creators.split(",") if c]:
                p_node = BNode()
                g.add((p_node, RDF.type, SCHEMA.Person))
                g.add((p_node, SCHEMA.name, Literal(person, lang="en")))
                g.add((dataset_ref, SCHEMA.creator, p_node))
        elif pub_node is not None:
            g.add((dataset_ref, SCHEMA.creator, pub_node))

        # Map contributor to SCHEMA.contributor (optional)
        contrib_dict = dataset_dict.get("contributor")
        if (
                contrib_dict
                and any(contrib_dict.get(lang) for lang in ("en", "fr"))
        ):
            c_node = BNode()
            g.add((c_node, RDF.type, SCHEMA.Organization))
            self._add_bilingual_triples(g, c_node, SCHEMA.name,
                                        contrib_dict, replace=False)
            g.add((dataset_ref, SCHEMA.contributor, c_node))

        # Map credit to SCHEMA.contributor (optional)
        credits = dataset_dict.get("credit") or []
        if isinstance(credits, str):
            credits = (
                json.loads(credits)
                if credits.strip().startswith("[")
                else [credits]
            )
        elif isinstance(credits, dict):
            credits = [credits]

        for credit_item in credits:
            credit_dict = (
                credit_item.get("credit_name")
                if isinstance(credit_item, dict)
                else credit_item
            )
            has_credit = isinstance(credit_dict, dict) and any(
                isinstance(v, str) and v.strip() for v in credit_dict.values()
            )
            if has_credit:
                cr_node = BNode()
                g.add((cr_node, RDF.type, SCHEMA.Organization))
                self._add_bilingual_triples(g, cr_node, SCHEMA.name,
                                            credit_dict)
                g.add((dataset_ref, SCHEMA.contributor, cr_node))

        # Map maintainer_contact_form or contact_information
        # to SCHEMA.ContactPoint
        for old_cp in list(g.objects(dataset_ref, SCHEMA.contactPoint)):
            for old_addr in list(g.objects(old_cp, SCHEMA.address)):
                g.remove((old_addr, None, None))
            g.remove((old_cp, None, None))
        g.remove((dataset_ref, SCHEMA.contactPoint, None))

        contact_information = dataset_dict.get("contact_information") or {}
        maintainer_contact_form = dataset_dict.get("maintainer_contact_form")
        self._add_contact(
            g, dataset_ref,
            contact_information,
            fallback=maintainer_contact_form,
        )

        # Map distributor to SCHEMA.ContactPoint
        distributor = dataset_dict.get("distributor")
        if distributor and distributor != contact_information:
            self._add_contact(
                g, dataset_ref,
                distributor,
            )

        # Map date_published to SCHEMA.datePublished (ISO 8601)
        if dataset_dict.get("date_published"):
            g.remove((dataset_ref, SCHEMA.datePublished, None))
            iso_pub = dataset_dict["date_published"].strip().replace(" ", "T")
            g.add((dataset_ref, SCHEMA.datePublished,
                   Literal(iso_pub, datatype=XSD.dateTime)))

        # Map date_modified to SCHEMA.dateModified (ISO 8601)
        mod_date = (
            dataset_dict.get("date_modified")
            or dataset_dict.get("federated_date_modified")
        )
        if mod_date:
            g.remove((dataset_ref, SCHEMA.dateModified, None))
            iso_mod = mod_date.strip().replace(" ", "T")
            g.add((dataset_ref, SCHEMA.dateModified,
                   Literal(iso_mod, datatype=XSD.dateTime)))

        # Map date_expires to SCHEMA.expires (ISO 8601)
        if dataset_dict.get("date_expires"):
            iso_exp = dataset_dict["date_expires"].strip().replace(" ", "T")
            g.add((dataset_ref, SCHEMA.expires,
                   Literal(iso_exp, datatype=XSD.dateTime)))

        # Map Temporal Coverage to SCHEMA.temporalCoverage
        start = dataset_dict.get("time_period_coverage_start")
        end = dataset_dict.get("time_period_coverage_end")
        if start and end:
            g.add((dataset_ref, SCHEMA.temporalCoverage,
                   Literal(f"{start}/{end}")))
        elif start:
            g.add((dataset_ref, SCHEMA.temporalCoverage,
                   Literal(f"{start}/..")))

        # Map dataset-level inLanguage to SCHEMA.inLanguage
        bilingual_fields = (
            dataset_dict.get("title_translated") or {},
            dataset_dict.get("notes_translated") or {},
        )
        resource_langs = {
            lang for res in dataset_dict.get("resources") or []
            for lang in (res.get("language") or [])
        }

        g.remove((dataset_ref, SCHEMA.inLanguage, None))
        for lang_code in ("en", "fr"):
            if (
                lang_code in resource_langs
                or any(field.get(lang_code) for field in bilingual_fields)
            ):
                g.add((dataset_ref, SCHEMA.inLanguage, Literal(lang_code)))

        # Map frequency to CR.isLiveDataset
        frequency = (dataset_dict.get("frequency") or "").strip().lower()
        non_live_frequencies = {"as_needed", "irregular",
                                "not_planned", "unknown", ""}
        is_live = frequency not in non_live_frequencies

        g.remove((dataset_ref, CR.isLiveDataset, None))
        g.add((dataset_ref, CR.isLiveDataset,
               Literal(is_live, datatype=XSD.boolean)))

        # Map subject and topic_category to SCHEMA.about
        for field_key in ("subject", "topic_category"):
            for val in dataset_dict.get(field_key) or []:
                if val:
                    g.add((dataset_ref, SCHEMA.about, Literal(str(val))))

        # Map collection to SCHEMA.genre
        if dataset_dict.get("collection"):
            g.add((dataset_ref, SCHEMA.genre,
                   Literal(str(dataset_dict["collection"]))))

        # Map audience to SCHEMA.audience
        audiences = dataset_dict.get("audience") or []
        if audiences:
            aud_node = URIRef(f"{dataset_ref}#audience")
            g.add((aud_node, RDF.type, SCHEMA.Audience))
            aud_str = (
                ", ".join(audiences)
                if isinstance(audiences, list)
                else str(audiences)
            )
            g.add((aud_node, SCHEMA.audienceType, Literal(aud_str)))
            g.add((dataset_ref, SCHEMA.audience, aud_node))

        # Map restrictions to SCHEMA.conditionsOfAccess
        restrictions = dataset_dict.get("restrictions")
        if restrictions:
            g.add((dataset_ref, SCHEMA.conditionsOfAccess,
                   Literal(restrictions)))

        # Map series (series_name, series_id) to SCHEMA.isPartOf
        series_name = dataset_dict.get("data_series_name")
        series_id = dataset_dict.get("data_series_issue_identification")
        if (
            (series_name and series_name.get("en") and series_name.get("fr"))
            or (series_id and series_id.get("en") and series_id.get("fr"))
        ):
            series_node = BNode()
            g.add((series_node, RDF.type, SCHEMA.CreativeWorkSeries))
            if series_name:
                self._add_bilingual_triples(g, series_node,
                                            SCHEMA.name, series_name)
            if series_id:
                self._add_bilingual_triples(g, series_node,
                                            SCHEMA.issueNumber, series_id)
            g.add((dataset_ref, SCHEMA.isPartOf, series_node))

        # Map isbn to SCHEMA.isbn
        if dataset_dict.get("isbn"):
            g.add((dataset_ref, SCHEMA.isbn,
                   Literal(str(dataset_dict["isbn"]))))

        # Map issn to SCHEMA.issn
        if dataset_dict.get("issn"):
            g.add((dataset_ref, SCHEMA.issn,
                   Literal(str(dataset_dict["issn"]))))

        # Map program_page_url (fallback url) to SCHEMA.sameAs
        g.remove((dataset_ref, SCHEMA.sameAs, None))

        def _parse_dict(value: object) -> dict[str, Any]:
            """Convert a dictionary, JSON string, or Python literal string
            into a dict."""
            if isinstance(value, dict):
                return value
            if isinstance(value, str) and value.strip():
                for parser in (json.loads, ast.literal_eval):
                    try:
                        parsed = parser(value)
                        if isinstance(parsed, dict):
                            return parsed
                    except (ValueError, SyntaxError, TypeError):
                        continue
            return {}

        ext_urls = (
            _parse_dict(dataset_dict.get("program_page_url"))
            or _parse_dict(dataset_dict.get("url"))
        )
        if ext_urls:
            self._add_bilingual_triples(g, dataset_ref,
                                        SCHEMA.sameAs, ext_urls)

        # Map doi to SCHEMA.sameAs
        doi = (dataset_dict.get("digital_object_identifier") or "").strip()
        if doi:
            if doi.lower().startswith("doi:"):
                doi = doi[4:].strip()
            doi_uri = (
                doi
                if doi.startswith("http")
                else f"https://doi.org/{doi.lstrip('/')}"
            )
            g.add((dataset_ref, SCHEMA.sameAs, Literal(doi_uri)))

        # Map Resources as SCHEMA.distribution
        file_objects = {str(s): s for s in g.subjects(RDF.type, CR.FileObject)}

        for resource in dataset_dict.get("resources", []):
            if not isinstance(resource, dict):
                continue

            res_id = resource.get("id", "")
            res_ref = next(
                (uri for s, uri in file_objects.items() if s.endswith(res_id)),
                URIRef(resource_uri(resource)),
            )
            res_type = resource.get("resource_type", "")

            # Map name_translated to SCHEMA.name and SCHEMA.alternateName
            res_names = resource.get("name_translated") or {}
            res_en_name = res_names.get("en") or res_names.get("en-t-fr")
            res_fr_name = res_names.get("fr") or res_names.get("fr-t-en")

            if res_en_name:
                g.remove((res_ref, SCHEMA.name, None))
                g.add((res_ref, SCHEMA.name, Literal(res_en_name)))
            if res_fr_name:
                g.remove((res_ref, SCHEMA.alternateName, None))
                g.add((res_ref, SCHEMA.alternateName,
                       Literal(res_fr_name, lang="fr")))

            # Map mimetype to SCHEMA.encodingFormat
            res_format = resource.get("format", "").strip().upper()
            mimetype = (
                resource.get("mimetype")
                or self._get_format_mimetype_map(res_format)
                or "application/octet-stream"
            )
            g.remove((res_ref, SCHEMA.encodingFormat, None))
            g.add((res_ref, SCHEMA.encodingFormat, Literal(mimetype)))

            # Map character_set to SCHEMA.encoding
            if resource.get("character_set"):
                g.add((res_ref, SCHEMA.encoding,
                       Literal(resource["character_set"])))

            # Map hash to CR.sha256 or CR.md5
            res_hash = resource.get("hash")
            if res_hash:
                g.remove((res_ref, SCHEMA.sha256, None))
                g.remove((res_ref, SCHEMA.md5, None))
                g.remove((res_ref, CR.md5, None))
                if len(res_hash) == 64:
                    g.add((res_ref, SCHEMA.sha256, Literal(res_hash)))
                elif len(res_hash) == 32:
                    g.add((res_ref, CR.md5, Literal(res_hash)))
            else:
                # if no hash is provided, assume that resource is
                # maintained at the endpoint
                g.remove((dataset_ref, CR.isLiveDataset, None))
                g.add((dataset_ref, CR.isLiveDataset,
                       Literal(True, datatype=XSD.boolean)))

            # Map language to SCHEMA.inLanguage
            g.remove((res_ref, SCHEMA.inLanguage, None))
            for lang_code in resource.get("language") or []:
                g.add((res_ref, SCHEMA.inLanguage, Literal(lang_code)))

            # Map resource_type to SCHEMA.genre
            if res_type:
                g.remove((res_ref, SCHEMA.genre, None))
                g.add((res_ref, SCHEMA.genre, Literal(res_type)))

        # Map version to SCHEMA.version
        version = str(
            dataset_dict.get("version")
            or "1.0.0"
        ).strip()
        g.remove((dataset_ref, SCHEMA.version, None))
        g.add((dataset_ref, SCHEMA.version, Literal(version)))

        # Generate citation and map to CR.citeAs
        pub_year = (dataset_dict.get("date_published") or "")[:4]
        parts = [
            org_pub.get("en", ""),
            f"({pub_year})" if pub_year else "",
            dataset_dict.get("title", ""),
            config.get("ckan.site_title", ""),
            str(self.g.value(dataset_ref, SCHEMA.url) or ""),
        ]
        cite_as = ". ".join(p for p in parts if p)

        if cite_as:
            g.remove((dataset_ref, CR.citeAs, None))
            g.add((dataset_ref, CR.citeAs, Literal(cite_as)))

    def _add_contact(
        self,
        g: Graph,
        dataset_ref: Union[URIRef, BNode],
        data_dict: dict[str, Any],
        fallback: Optional[Any] = None,
    ) -> None:
        if not data_dict and not fallback:
            return

        en, fr = {}, {}
        if data_dict:
            contact = (
                json.loads(data_dict)
                if isinstance(data_dict, str)
                else data_dict
            )
            en = contact.get("en") or {}
            fr = contact.get("fr") or {}

        fb_en = fallback.get("en") if isinstance(fallback, dict) else None
        fb_fr = fallback.get("fr") if isinstance(fallback, dict) else None

        if not (en or fr or fb_en or fb_fr):
            return

        cp_node = BNode()
        g.add((cp_node, RDF.type, SCHEMA.ContactPoint))

        name_en = en.get("organization_name")
        name_fr = fr.get("organization_name")
        if name_en:
            g.add((cp_node, SCHEMA.name, Literal(name_en, lang="en")))
        if name_fr:
            g.add((cp_node, SCHEMA.name, Literal(name_fr, lang="fr")))

        direct_map = (
            ("phone", SCHEMA.telephone),
            ("electronic_mail_address", SCHEMA.email),
            ("role", SCHEMA.contactType),
        )

        for key, pred in direct_map:
            val_en = en.get(key)
            val_fr = fr.get(key)
            if val_en and val_en == val_fr:
                g.add((cp_node, pred, Literal(val_en)))
            else:
                if val_en:
                    g.add((cp_node, pred, Literal(val_en, lang="en")))
                if val_fr:
                    g.add((cp_node, pred, Literal(val_fr, lang="fr")))

        url_en = en.get("contact_form") or fb_en
        url_fr = fr.get("contact_form") or fb_fr
        if url_en and url_en == url_fr:
            g.add((cp_node, SCHEMA.url, Literal(url_en)))
        else:
            if url_en:
                g.add((cp_node, SCHEMA.url, Literal(url_en, lang="en")))
            if url_fr:
                g.add((cp_node, SCHEMA.url, Literal(url_fr, lang="fr")))

        address_map = (
            ("address", SCHEMA.streetAddress),
            ("delivery_point", SCHEMA.streetAddress),
            ("city", SCHEMA.addressLocality),
            ("administrative_area", SCHEMA.addressRegion),
            ("postal_code", SCHEMA.postalCode),
            ("country", SCHEMA.addressCountry),
        )

        addr_node = None
        for key, pred in address_map:
            val_en = en.get(key)
            val_fr = fr.get(key)
            if val_en or val_fr:
                if addr_node is None:
                    addr_node = BNode()
                    g.add((addr_node, RDF.type, SCHEMA.PostalAddress))
                    g.add((cp_node, SCHEMA.address, addr_node))
                if val_en and val_en == val_fr:
                    g.add((addr_node, pred, Literal(val_en)))
                else:
                    if val_en:
                        g.add((addr_node, pred, Literal(val_en, lang="en")))
                    if val_fr:
                        g.add((addr_node, pred, Literal(val_fr, lang="fr")))

        g.add((dataset_ref, SCHEMA.contactPoint, cp_node))

    def _get_format_mimetype_map(self, format: Optional[str]) -> str:
        """Map format to mimetype using canada_resource_format preset."""
        if not format:
            return ""

        preset = scheming_get_preset("canada_resource_format")
        choices = preset.get("choices") if preset else []
        mapping = {}
        for choice in choices:
            val = (choice.get("value") or "").strip().upper()
            mime = (choice.get("mimetype") or "").strip()
            if val and mime:
                mapping[val] = mime
        return mapping.get(format, "")

    def _recordset_graph(
        self,
        dataset_ref: Union[URIRef, BNode],
        resource_ref: Union[URIRef, BNode],
        resource_dict: dict[str, Any],
    ) -> None:
        """Map resource Data Dictionary to MLCroissant 1.1
        compliant JSON-LD."""
        res_id = resource_dict.get("id")
        if not res_id or (
            not asbool(resource_dict.get("datastore_active"))
            and resource_dict.get("url_type") != "upload"
        ):
            return

        try:
            datastore_info = get_action("datastore_info")(
                {"ignore_auth": True},
                {"id": res_id},
            )
        except Exception:
            return

        fields = [
            f for f in ((datastore_info or {}).get("fields") or [])
            if isinstance(f, dict) and f.get("id") and f.get("id") != "_id"
        ]
        if not fields:
            return

        # Map data dictionary to CR.RecordSet
        recordset_ref = BNode()
        self.g.add((recordset_ref, RDF.type, CR.RecordSet))
        self.g.add((recordset_ref, SCHEMA.name, Literal(res_id)))

        # Map bilingual resource title to SCHEMA.alternateName
        self._add_bilingual_triples(
            self.g,
            recordset_ref,
            SCHEMA.alternateName,
            resource_dict.get("name_translated"),
        )

        # Map total records (including 0) to CR.annotation
        row_count = (datastore_info.get("meta") or {}).get("count")
        if row_count is not None:
            try:
                count_val = int(row_count)
            except (ValueError, TypeError):
                pass
            else:
                if count_val >= 0:
                    count_ref = BNode()
                    self.g.add((count_ref, RDF.type, CR.Field))
                    self.g.add((count_ref, SCHEMA.name,
                                Literal(f"{res_id}/records/count")))
                    self.g.add((count_ref, CR.value,
                                Literal(count_val, datatype=XSD.integer)))
                    self.g.add((count_ref, CR.dataType, SCHEMA.Integer))
                    self.g.add((recordset_ref, CR.annotation, count_ref))

        for field in fields:
            field_id = field["id"]
            field_ref = BNode()
            self.g.add((recordset_ref, CR.field, field_ref))
            self.g.add((field_ref, RDF.type, CR.Field))
            self.g.add((field_ref, SCHEMA.name, Literal(field_id)))

            info = field.get("info") or {}

            # Map data dictionary bilingual labels to SCHEMA.alternateName
            label_en = (info.get("label_en") or "").strip()
            label_fr = (info.get("label_fr") or "").strip()
            if label_en or label_fr:
                self._add_bilingual_triples(
                    self.g,
                    field_ref,
                    SCHEMA.alternateName,
                    {"en": label_en, "fr": label_fr},
                )

            # Map data dictionary bilingual description to SCHEMA.description
            notes_en = (info.get("notes_en") or "").strip()
            notes_fr = (info.get("notes_fr") or "").strip()
            if notes_en or notes_fr:
                self._add_bilingual_triples(
                    self.g,
                    field_ref,
                    SCHEMA.description,
                    {"en": notes_en, "fr": notes_fr},
                )

            # Map data dictionary type to CR.dataType
            raw_type = (
                info.get("type_override")
                or info.get("datastore_type")
                or field.get("type")
                or ""
            ).strip().lower()
            base_type = raw_type.split("(", 1)[0].strip()
            is_array = base_type.startswith("_") or base_type.endswith("[]")
            lookup_type = (
                base_type.removeprefix("_").removesuffix("[]").strip()
                if is_array
                else base_type
            )
            if field_type := CROISSANT_FIELD_TYPES.get(lookup_type):
                self.g.add((field_ref, CR.dataType, field_type))
                if is_array:
                    self.g.add((field_ref, CR.isArray,
                                Literal(True, datatype=XSD.boolean)))

            # Map primary/unique keys to CR.key
            schema_meta = field.get("schema") or {}
            if schema_meta.get("is_index") or schema_meta.get("uniquekey"):
                self.g.add((recordset_ref, CR.key, field_ref))

            # Map source column extraction link to cr:FileObject
            source_ref = BNode()
            extract_ref = BNode()
            self.g.add((field_ref, CR.source, source_ref))
            self.g.add((source_ref, CR.fileObject, resource_ref))
            self.g.add((source_ref, CR.extract, extract_ref))
            self.g.add((extract_ref, CR.column, Literal(field_id)))

        self.g.add((dataset_ref, CR.recordSet, recordset_ref))
