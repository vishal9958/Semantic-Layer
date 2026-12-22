"""
Azure AI Search — index definitions.
"""
from app.core.config import settings

DOC_CHUNKS_INDEX = "doc_chunks"
DOC_TABLES_INDEX = "doc_tables"
DOC_PROFILES_INDEX = "doc_profiles"

_EMBEDDING_DIMENSIONS = {
    "text-embedding-3-small": 1536,
    "text-embedding-ada-002": 1536,
    "text-embedding-3-large": 3072,
}


def _vector_dims() -> int:
    model = (settings.AZURE_OPENAI_EMBEDDING_DEPLOYMENT or "text-embedding-3-small").lower()
    return _EMBEDDING_DIMENSIONS.get(model, 1536)


def _search_sdk():
    from azure.core.credentials import AzureKeyCredential
    from azure.search.documents import SearchClient
    from azure.search.documents.indexes import SearchIndexClient
    from azure.search.documents.indexes.models import (
        HnswAlgorithmConfiguration,
        SearchField,
        SearchFieldDataType,
        SearchIndex,
        SimpleField,
        SearchableField,
        VectorSearch,
        VectorSearchProfile,
    )
    from azure.search.documents.models import VectorizedQuery
    return (
        AzureKeyCredential, SearchClient, SearchIndexClient,
        HnswAlgorithmConfiguration, SearchField, SearchFieldDataType,
        SearchIndex, SimpleField, SearchableField, VectorSearch,
        VectorSearchProfile, VectorizedQuery,
    )


def _make_index(name: str, fields, vector_field: str = "content_vector"):
    (
        AzureKeyCredential, SearchClient, SearchIndexClient,
        HnswAlgorithmConfiguration, SearchField, SearchFieldDataType,
        SearchIndex, SimpleField, SearchableField, VectorSearch,
        VectorSearchProfile, VectorizedQuery,
    ) = _search_sdk()
    return SearchIndex(
        name=name,
        fields=fields,
        vector_search=VectorSearch(
            algorithms=[HnswAlgorithmConfiguration(name="hnsw")],
            profiles=[VectorSearchProfile(name="vec-profile", algorithm_configuration_name="hnsw")],
        ),
    )


def _ontology_terms_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="term_id", type=SearchFieldDataType.String, retrievable=True),
        SearchableField(name="term"),
        SearchableField(name="synonyms_text"),
        SearchableField(name="definition"),
        SearchableField(name="formula"),
        SearchableField(name="condition"),
        SearchField(name="category", type=SearchFieldDataType.String, filterable=True, facetable=True),
        SearchField(name="data_scope", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="is_active", type=SearchFieldDataType.Boolean, filterable=True),
        SearchField(name="table_mappings_json", type=SearchFieldDataType.String, retrievable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _table_descriptions_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="schema_name", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="table_name", type=SearchFieldDataType.String, filterable=True, searchable=True),
        SearchField(name="full_name", type=SearchFieldDataType.String, retrievable=True),
        SearchableField(name="description"),
        SearchableField(name="kpi_summary"),
        SearchField(name="business_domain", type=SearchFieldDataType.String, filterable=True, searchable=True),
        SearchableField(name="column_descriptions"),
        SearchField(name="is_active", type=SearchFieldDataType.Boolean, filterable=True),
        SearchField(name="table_json", type=SearchFieldDataType.String, retrievable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _business_rules_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="rule_id", type=SearchFieldDataType.String, retrievable=True),
        SearchableField(name="rule"),
        SearchField(name="rule_type", type=SearchFieldDataType.String, filterable=True),
        SearchField(
            name="applies_to",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
            searchable=True,
        ),
        SearchField(name="data_scope", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="is_active", type=SearchFieldDataType.Boolean, filterable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _tribal_knowledge_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="entry_id", type=SearchFieldDataType.String, retrievable=True),
        SearchableField(name="title"),
        SearchableField(name="content"),
        SearchField(name="scope", type=SearchFieldDataType.String, filterable=True),
        SearchField(
            name="applies_to",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
            searchable=True,
        ),
        SearchField(name="time_range", type=SearchFieldDataType.String, retrievable=True),
        SearchField(name="data_scope", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="is_active", type=SearchFieldDataType.Boolean, filterable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _query_examples_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="example_id", type=SearchFieldDataType.String, retrievable=True),
        SearchableField(name="natural_language"),
        SearchableField(name="sql_text"),
        SearchField(
            name="tags",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
        ),
        SearchField(
            name="tables_involved",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
        ),
        SearchField(name="is_active", type=SearchFieldDataType.Boolean, filterable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _doc_chunks_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="document_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="source_id", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="file_name"),
        SearchField(name="page", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchField(name="chunk_id", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchableField(name="content"),
        SearchField(name="created_at", type=SearchFieldDataType.String, filterable=True, sortable=True),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _doc_tables_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="document_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="source_id", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="file_name"),
        SearchField(name="page", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchField(name="table_index", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchableField(name="col_headers"),
        SearchableField(name="description"),
        SearchField(name="table_json", type=SearchFieldDataType.String, retrievable=True),
        SearchField(name="created_at", type=SearchFieldDataType.String, filterable=True, sortable=True),
        SearchField(
            name="description_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]


def _doc_profiles_fields():
    (_, _, _, _, SearchField, SearchFieldDataType, _, _, SearchableField, _, _, _) = _search_sdk()
    return [
        SearchField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SearchField(name="workspace_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="document_id", type=SearchFieldDataType.String, filterable=True),
        SearchField(name="source_id", type=SearchFieldDataType.String, filterable=True),
        SearchableField(name="file_name"),
        SearchField(name="doc_type", type=SearchFieldDataType.String, filterable=True, searchable=True),
        SearchableField(name="summary"),
        SearchableField(name="topics"),
        SearchField(name="page_count", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchField(name="chunk_count", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchField(name="table_count", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
        SearchField(name="created_at", type=SearchFieldDataType.String, filterable=True, sortable=True),
        SearchField(
            name="summary_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            vector_search_dimensions=_vector_dims(),
            vector_search_profile_name="vec-profile",
        ),
    ]
