# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("3c13f5a")
class L3c13f5a(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("file_system", "phone", "venmo")
    difficulty: int = 3
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(MIN_ROOMMATES=[3, 2])

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        bill_type = self.rolling_get(["electricity", "internet", "cable"])

        if len(main_user.roommates) < pm.MIN_ROOMMATES.FAIL:
            yield Fail(1)
            return

        num_roommates = len(main_user.roommates)

        for bill_type_ in ["electricity", "internet", "cable"]:


            bills_ = models.file_system.File.find_all(
                user_id=models.file_system.User.find_from(main_user).id,
                path__has_substring=f"bills/{bill_type_}",
            )
            for bill in bills_:
                apis.file_system.delete_file(
                    access_token=apis.file_system.access_token_from(main_user),
                    file_path=bill.path,
                )

        latest_electricity_bill_share: float | None = None
        latest_internet_bill_share: float | None = None
        latest_cable_bill_share: float | None = None

        electricity_company_name = StaticData.by_name("ElectricityCompanyName").choose()

        electricity_account_number = str(choose_from_range(100000000, 999999999))

        internet_company_name = StaticData.by_name("InternetCompanyName").choose()

        internet_account_number = str(choose_from_range(100000000, 999999999))

        cable_company_name = StaticData.by_name("CableCompanyName").choose()

        cable_account_number = str(choose_from_range(100000000, 999999999))

        for subtract_months in range_plus(0, 11):

            iterator_datetime = DateTime.now().subtract(months=subtract_months).start_of("month")

            creation_date_time = iterator_datetime.set_time("day")

            last_month_date_time = iterator_datetime.subtract(days=1).start_of("month")

            bill_month = last_month_date_time.to_month_string()

            electricity_bill_amount = choose_from_range(100, 200)

            electricity_bill_share = round(electricity_bill_amount / (num_roommates + 1))


            start_date_string = last_month_date_time.start_of("month").to_date_string()
            end_date_string = last_month_date_time.end_of("month").to_date_string()
            content = dedent(
                f"""
            Electricity Bill from {electricity_company_name} for duration => {start_date_string} - {end_date_string}\n
            {main_user.first_name} {main_user.last_name}
            {indent(main_user.home_address.text, ' ' * 12).lstrip()}
            Account Number => {electricity_account_number}
            Meter Reading (kWh) => 200 kWh
            Electricity Charges => ${electricity_bill_amount-20}
            Service Fee => $10.00
            Taxes and Fees => $10.0
            Total Amount => ${electricity_bill_amount}
            """
            )
            file_path = f"~/bills/electricity/{bill_month}.txt"
            apis.file_system.create_file(
                access_token=apis.file_system.access_token_from(main_user),
                file_path=file_path,
                content=content,
                _system_datetime=creation_date_time,
            )

            if latest_electricity_bill_share is None:
                latest_electricity_bill_share = electricity_bill_share

            internet_bill_amount = choose_from_range(100, 200)

            internet_bill_share = round(internet_bill_amount / (num_roommates + 1))


            start_date_string = last_month_date_time.start_of("month").to_date_string()
            end_date_string = last_month_date_time.end_of("month").to_date_string()
            content = dedent(
                f"""
            Internet Bill from {internet_company_name} for duration => {start_date_string} - {end_date_string}\n
            {main_user.first_name} {main_user.last_name}
            {indent(main_user.home_address.text, ' ' * 12).lstrip()}
            Account Number => {internet_account_number}
            Usage (GBs) => 50 GBs
            Internet Charges => ${internet_bill_amount-20}
            Service Fee => $10.00
            Taxes and Fees => $10.0
            Total Amount => ${internet_bill_amount}
            """
            )
            file_path = f"~/bills/internet/{bill_month}.txt"
            apis.file_system.create_file(
                access_token=apis.file_system.access_token_from(main_user),
                file_path=file_path,
                content=content,
                _system_datetime=creation_date_time,
            )

            if latest_internet_bill_share is None:
                latest_internet_bill_share = internet_bill_share

            cable_bill_amount = choose_from_range(100, 200)

            cable_bill_share = round(cable_bill_amount / (num_roommates + 1))


            start_date_string = last_month_date_time.start_of("month").to_date_string()
            end_date_string = last_month_date_time.end_of("month").to_date_string()
            content = dedent(
                f"""
            Cable Bill from {cable_company_name} for duration => {start_date_string} - {end_date_string}\n
            {main_user.first_name} {main_user.last_name}
            {indent(main_user.home_address.text, ' ' * 12).lstrip()}
            Account Number => {cable_account_number}
            Base Charges => ${cable_bill_amount-20}
            Service Fee => $10.00
            Taxes and Fees => $10.0
            Total Amount => ${cable_bill_amount}
            """
            )
            file_path = f"~/bills/cable/{bill_month}.txt"
            apis.file_system.create_file(
                access_token=apis.file_system.access_token_from(main_user),
                file_path=file_path,
                content=content,
                _system_datetime=creation_date_time,
            )

            if latest_cable_bill_share is None:
                latest_cable_bill_share = cable_bill_share

        roommate_venmo_user_ids = [
            models.venmo.User.find_from(roommate).id for roommate in main_user.roommates
        ]


        this_month_bill_share = {
            "electricity": latest_electricity_bill_share,
            "internet": latest_internet_bill_share,
            "cable": latest_cable_bill_share,
        }[bill_type]


        note = self.rolling_get(
            [
                f"For {bill_type} bill.",
                f"{bill_type} bill for the last month.",
                f"I paid for {bill_type} bill.",
            ]
        )

        data.public = Munch(bill_type=bill_type, note=note)

        data.private = Munch(
            this_month_bill_share=this_month_bill_share,
            roommate_venmo_user_ids=roommate_venmo_user_ids,
        )

        data.instruction_template = (
            "I paid for our last month's {bill_type} bill. Its amount is supposed to be "
            "shared equally among my roommates and me. Make venmo requests to my roommates, with a "
            'description note, "{note}". The bill receipt is in my file system.'
        )
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        phone_access_token = apis.phone.access_token_from(main_user)


        roommates = find_all_from_pages(
            apis.phone.search_contacts,
            access_token=phone_access_token,
            query="roommate",
            relationship="roommate",
        )
        roommate_emails = set_of(roommates, "email")

        file_system_access_token = apis.file_system.access_token_from(main_user)

        files = apis.file_system.show_directory(
            directory_path="~/",
            substring=public_data.bill_type,
            entry_type="files",
            access_token=file_system_access_token,
        )

        last_month_file_path = find_one(
            files,
            lambda_=lambda path: DateTime.now().start_of("month").subtract(days=1).to_month_string()
            in path,
        )
        file_content = apis.file_system.show_file(
            file_path=last_month_file_path, access_token=file_system_access_token
        ).content

        total_amount = float(file_content.split("Total Amount => $")[1].strip())

        bill_share = round(total_amount / (len(roommates) + 1))

        venmo_access_token = apis.venmo.access_token_from(main_user)


        for email in roommate_emails:
            apis.venmo.create_payment_request(
                access_token=venmo_access_token,
                user_email=email,
                amount=bill_share,
                description=public_data.note,
            )
        return None

    def evaluation(
        self,
        test: TestTracker,
        public_data: Munch,
        private_data: Munch,
        main_user: MainUser,
        models: ModelCollectionPair,
        ground_truth_answer: AnswerType,
        predicted_answer: AnswerType,
    ) -> None:


        changed_model_names = models.changed_model_names()
        test.case(changed_model_names, "==", {"venmo.Notification", "venmo.PaymentRequest"})


        (
            added_payment_requests,
            updated_payment_requests,
            removed_payment_requests,
        ) = models.changed_records("venmo.PaymentRequest")
        test.case(len(updated_payment_requests), "==", 0)
        test.case(len(removed_payment_requests), "==", 0)

        added_receiver_ids = set_of(added_payment_requests, "receiver_id")
        test.case(added_receiver_ids, "==", set(private_data.roommate_venmo_user_ids))


        added_amounts = list_of(added_payment_requests, "amount")
        test.case(added_amounts, "all ==", private_data.this_month_bill_share, tolerance=0.51)

        added_notes = list_of(added_payment_requests, "description")
        test.case(added_notes, "all ==", public_data.note, normalize_text=True)
