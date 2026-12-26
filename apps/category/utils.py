import calendar

from django.utils import timezone


def get_month_date_range(request, default_to_current=True):
    """
    Determine the date range for filtering based on query parameters.

    Priority:
      1. start_date + end_date  — explicit range
      2. month + year           — calendar month (year alone → full year)
      3. default_to_current=True → current calendar month
      4. default_to_current=False → (None, None)
    """
    today = timezone.now().date()
    start_date_param = request.query_params.get("start_date")
    end_date_param = request.query_params.get("end_date")
    month_param = request.query_params.get("month")
    year_param = request.query_params.get("year")

    # 1. Explicit start/end date range
    if start_date_param and end_date_param:
        try:
            start_date = timezone.datetime.strptime(start_date_param, "%Y-%m-%d").date()
            end_date = timezone.datetime.strptime(end_date_param, "%Y-%m-%d").date()
            return start_date, end_date
        except (ValueError, TypeError):
            pass

    # 2. Month / year filter
    has_year = year_param is not None
    has_month = month_param is not None

    if has_year or has_month:
        try:
            year = int(year_param) if year_param else today.year
        except (ValueError, TypeError):
            year = today.year

        if has_month:
            try:
                month = int(month_param)
                if 1 <= month <= 12:
                    last_day = calendar.monthrange(year, month)[1]
                    start_date = today.replace(year=year, month=month, day=1)
                    end_date = today.replace(year=year, month=month, day=last_day)
                    return start_date, end_date
            except (ValueError, TypeError):
                pass

        # Year only → full year
        start_date = today.replace(year=year, month=1, day=1)
        end_date = today.replace(year=year, month=12, day=31)
        return start_date, end_date

    # 3. No parameters
    if not default_to_current:
        return None, None

    # 4. Default: current calendar month
    start_date = today.replace(day=1)
    last_day = calendar.monthrange(today.year, today.month)[1]
    end_date = today.replace(day=last_day)
    return start_date, end_date
