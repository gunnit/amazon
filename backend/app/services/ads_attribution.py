"""Amazon console attribution across account and campaign formats."""
from sqlalchemy import case, func, select


def console_metric(model, seven_day, fourteen_day):
    # The uncorrelated campaign set is evaluated independently of the outer
    # query, including in exports that group several accounts together.
    from app.models.advertising import AdvertisingCampaign
    from app.models.amazon_account import AccountType, AmazonAccount

    vendor_sp = (
        select(AdvertisingCampaign.id)
        .join(AmazonAccount, AmazonAccount.id == AdvertisingCampaign.account_id)
        .where(
            AmazonAccount.account_type == AccountType.VENDOR,
            func.lower(func.replace(AdvertisingCampaign.campaign_type, "_", "")).in_(["sp", "sponsoredproducts"]),
        )
        .correlate(None)
    )
    return case((model.campaign_id.in_(vendor_sp), fourteen_day), else_=seven_day)


def console_sales(model):
    return console_metric(model, model.attributed_sales_7d, model.attributed_sales_14d)


def console_units(model):
    return console_metric(model, model.attributed_units_ordered_7d, model.attributed_units_ordered_14d)


def complete_sum(column):
    """NULL when a requested attribution metric is absent from any contributing row."""
    return case((func.count(column) == func.count(), func.sum(column)))
