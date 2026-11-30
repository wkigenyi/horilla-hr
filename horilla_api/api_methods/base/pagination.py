"""Shared pagination for the API's hand-rolled list views."""

from django.db.models.query import QuerySet
from rest_framework.pagination import PageNumberPagination


class HorillaPageNumberPagination(PageNumberPagination):
    """
    Page-number pagination that actually honours ``?page_size=``.

    Every list view here instantiates its paginator by hand rather than going
    through DRF's generic machinery, and each one used a stock
    ``PageNumberPagination``. That class has no ``page_size_query_param``, so
    ``?page_size=`` was silently ignored and every page was 20 rows -- despite
    the Swagger parameter list advertising it (``horilla_api/docs.py``). A
    client wanting 50 rows had to make three round trips and could not tell
    why.

    ``max_page_size`` is what stops the parameter becoming a cheap way to ask
    the server to serialize an entire table.

    Defaults are unchanged: omit the parameter and you still get
    ``REST_FRAMEWORK["PAGE_SIZE"]`` rows, so this is additive for existing
    callers.
    """

    page_size_query_param = "page_size"
    max_page_size = 100

    def paginate_queryset(self, queryset, request, view=None):
        return super().paginate_queryset(order_for_paging(queryset), request, view)


def order_for_paging(queryset):
    """
    Give an unordered queryset a stable order before it is cut into pages.

    Without an ORDER BY, PostgreSQL may return rows in a different order for
    each page's query, so a client walking every page sees some records twice
    and never sees others (Django warns with ``UnorderedObjectListWarning``).
    Most list views here paginate ``Model.objects.all()`` or a permission- or
    filter-narrowed version of it, on models with no ``Meta.ordering``.

    Ordering by primary key happens here, after the view has applied its
    permission and filter narrowing, and only when the view chose no order of
    its own; an explicit ``order_by`` or a model's ``Meta.ordering`` is left
    alone. ``values()``, combined (``union``) and sliced querysets are left as
    they are: Django refuses to reorder a slice, and adding a column to the
    ORDER BY of the others can change what they return.
    """
    if (
        isinstance(queryset, QuerySet)
        and not queryset.ordered
        and queryset._fields is None
        and not queryset.query.combinator
        and not queryset.query.is_sliced
    ):
        return queryset.order_by("pk")
    return queryset
