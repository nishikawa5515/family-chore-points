from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Sum
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.vary import vary_on_headers
from django.views.decorators.http import require_http_methods, require_POST

from .models import Award, Chore, Member, Report, Settlement
from .periods import period_of
from .services import WorkflowError, approve, close_child_months, close_months, end_report, report_times, submit_report


class SubmissionForm(forms.Form):
    submission = forms.UUIDField()


class ChoreForm(forms.ModelForm):
    class Meta:
        model = Chore
        fields = ["name", "points", "active"]


def require_parent(member):
    if not member.is_parent:
        raise PermissionDenied


def family_reports(member):
    reports = Report.objects.filter(child__household_id=member.household_id)
    return reports if member.is_parent else reports.filter(child=member)


def page(request, items):
    return Paginator(items, 25).get_page(request.GET.get("page"))


@login_required
def home(request):
    member = request.user
    current = period_of(timezone.now())
    reports = family_reports(member)
    pending = reports.filter(award__isnull=True, ending="")
    awards = Award.objects.filter(report__child__household_id=member.household_id, month=current, report__ending="")
    balances = dict(awards.values_list("report__child_id").annotate(total=Sum("report__points")))
    children = Member.objects.filter(household_id=member.household_id, role=Member.Role.CHILD, is_active=True).only("first_name", "username").order_by("id")
    if not member.is_parent:
        children = children.exclude(pk=member.pk)
    context = {
        "month": current, "balance": sum(balances.values()) if member.is_parent else balances.get(member.pk, 0),
        "children": [(child.label, balances.get(child.pk, 0)) for child in children],
    }
    if member.is_parent:
        queue = pending.select_related("child").only("name", "points", "reported_at", "child__first_name", "child__username")
        context["pending"] = page(request, queue.order_by("reported_at", "pk"))
        context["pending_count"] = context["pending"].paginator.count
    else:
        context["pending_count"] = pending.count()
        available = report_times(member, timezone.now())
        tasks = Chore.objects.filter(household_id=member.household_id, active=True).order_by("pk")
        context["tasks"] = sorted(
            [(task, uuid4(), available.get(task.pk)) for task in tasks],
            key=lambda entry: entry[2] is not None,
        )
    return render(request, "chores/home.html", context)


HISTORY_STATES = {"approved": "承認済み", "pending": "未承認", **dict(Report.End.choices)}


@login_required
@never_cache
@vary_on_headers("X-History-Fragment")
def history(request):
    reports = family_reports(request.user).select_related("award")
    if request.user.is_parent:
        reports = reports.select_related("child").defer("child__password", "child__email", "child__verified_email")
    status = request.GET.get("status", "")
    if status in ("approved", "pending"):
        reports = reports.filter(ending="", award__isnull=status == "pending")
    elif status in Report.End.values:
        reports = reports.filter(ending=status)
    else:
        status = ""
    oldest_first = request.GET.get("order") == "oldest"
    reports = reports.order_by("reported_at", "pk") if oldest_first else reports.order_by("-reported_at", "-pk")
    template = "chores/history_results.html" if request.headers.get("X-History-Fragment") == "1" else "chores/history.html"
    return render(request, template, {"records": page(request, reports), "status": status,
                  "states": HISTORY_STATES, "oldest_first": oldest_first, "current_period": period_of(timezone.now())})


@login_required
def catalog(request):
    require_parent(request.user)
    return render(request, "chores/catalog.html", {"tasks": Chore.objects.filter(household_id=request.user.household_id).order_by("-active", "pk")})


@login_required
@require_http_methods(["GET", "POST"])
def edit_chore(request, pk=None):
    require_parent(request.user)
    chore = get_object_or_404(Chore, pk=pk, household_id=request.user.household_id) if pk else Chore(household_id=request.user.household_id)
    form = ChoreForm(request.POST if request.method == "POST" else None, instance=chore)
    if request.method == "POST" and form.is_valid():
        if chore.pk:
            form.save(commit=False).save(update_fields=ChoreForm.Meta.fields)
        else:
            form.save()
        messages.success(request, "お手伝いを保存しました。")
        return redirect("catalog")
    return render(request, "chores/edit.html", {"form": form, "chore": chore})


@login_required
@require_POST
def report(request, pk):
    if request.user.role != Member.Role.CHILD:
        raise PermissionDenied
    form = SubmissionForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("ホーム画面を開き直して報告してください。")
    try:
        record = submit_report(request.user, pk, form.cleaned_data["submission"])
    except WorkflowError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"「{record.name}」の報告を受け付けました。状態は報告履歴で確認できます。")
    return redirect("home")


@login_required
@require_POST
def approve_report(request, pk):
    require_parent(request.user)
    try:
        approve(request.user, pk)
    except WorkflowError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "承認済みです。ポイント履歴に記録しました。")
    return redirect("home")


@login_required
@require_POST
def finish_report(request, pk, ending):
    try:
        end_report(request.user, pk, ending, request.POST.get("reason", ""))
    except WorkflowError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"「{ending.label}」として記録しました。")
    return redirect("history")


@login_required
def settlements(request):
    rows = Settlement.objects.filter(child__household_id=request.user.household_id).select_related("child").order_by("-month", "child_id")
    if request.user.is_parent:
        close_months(household_id=request.user.household_id)
    else:
        close_child_months(request.user.pk)
        rows = rows.filter(child=request.user)
    return render(request, "chores/settlements.html", {"records": page(request, rows), "current_period": period_of(timezone.now())})


@login_required
@require_http_methods(["GET", "POST"])
def mark_paid(request, pk):
    require_parent(request.user)
    settlement = get_object_or_404(Settlement, pk=pk, child__household_id=request.user.household_id)
    instant = timezone.now()
    if settlement.month >= period_of(instant):
        messages.error(request, "支払いは締め日の翌日（21日）から記録できます。")
        return redirect("settlements")
    if request.method == "GET":
        if settlement.paid_at or not settlement.amount:
            return redirect("settlements")
        return render(request, "chores/payment.html", {"settlement": settlement})
    changed = Settlement.objects.filter(pk=pk, child__household_id=request.user.household_id, paid_at=None, amount__gt=0).update(
        paid_at=instant, paid_by=request.user
    )
    if changed:
        messages.success(request, "支払い済みとして記録しました。")
    return redirect("settlements")
