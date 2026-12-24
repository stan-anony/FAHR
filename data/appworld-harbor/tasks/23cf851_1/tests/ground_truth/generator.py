# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("23cf851")
class L23cf851TaskGenerator(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("venmo",)
    difficulty: int = 1
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_ROOMMATES=[3],
        MIN_FRIENDS=[3],
        MIN_COWORKERS=[3],
        MIN_LIKES_RECENT=[10],
        MIN_LIKES_OLD=[10],
        MIN_LIKED_RECENT=[5],
        MIN_LIKED_OLD=[5],
        MAX_LIKED_RECENT_TRANSACTIONS=[45],
        MAX_LIKED_OLD_TRANSACTIONS=[45],
    )

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        threshold_duration = self.rolling_get(["month", "year"])

        sent_received = self.rolling_get(["sent", "received", "sent or received"])


        if (
            len(main_user.roommates) < pm.MIN_ROOMMATES.FAIL
            or len(main_user.friends) < pm.MIN_FRIENDS.FAIL
            or len(main_user.coworkers) < pm.MIN_COWORKERS.FAIL
        ):
            yield Fail(1)

        threshold_datetime = DateTime.now().start_of(threshold_duration)


        venmo_user = models.venmo.User.find_from(main_user)
        transactions_recent = []
        if "sent" in sent_received:
            transactions_recent += models.venmo.Transaction.find_all(
                sender_id=venmo_user.id, created_at__ge=threshold_datetime
            )
        if "received" in sent_received:
            transactions_recent += models.venmo.Transaction.find_all(
                receiver_id=venmo_user.id, created_at__ge=threshold_datetime
            )
        transactions_recent = unique_by(transactions_recent, "id")
        received_num_likes_recent = sum_of(transactions_recent, "like_count")
        if received_num_likes_recent <= pm.MIN_LIKES_RECENT.FAIL:
            yield Fail(2)

        if (
            len(find_all(transactions_recent, like_count__ge=1))
            > pm.MAX_LIKED_RECENT_TRANSACTIONS.FAIL
        ):
            yield Fail(3)


        transactions_old = []
        if "sent" in sent_received:
            transactions_old += models.venmo.Transaction.find_all(
                sender_id=venmo_user.id, created_at__lt=threshold_datetime
            )
        if "received" in sent_received:
            transactions_old += models.venmo.Transaction.find_all(
                receiver_id=venmo_user.id, created_at__lt=threshold_datetime
            )
        transactions_old = unique_by(transactions_old, "id")
        received_num_likes_old = sum_of(transactions_old, "like_count")
        if received_num_likes_old < pm.MIN_LIKES_OLD.FAIL:
            yield Fail(4)

        if len(find_all(transactions_old, like_count__ge=1)) > pm.MAX_LIKED_OLD_TRANSACTIONS.FAIL:
            yield Fail(5)

        given_num_likes_recent = models.venmo.TransactionLike.count(
            user_id=venmo_user.id, created_at__ge=threshold_datetime
        )
        if given_num_likes_recent < pm.MIN_LIKED_RECENT.FAIL:
            yield Fail(6)

        given_num_likes_old = models.venmo.TransactionLike.count(
            user_id=venmo_user.id, created_at__lt=threshold_datetime
        )
        if given_num_likes_old < pm.MIN_LIKED_OLD.FAIL:
            yield Fail(7)

        data.public.sent_received = sent_received
        data.public.threshold_duration = threshold_duration

        data.instruction_template = (
            "How many likes did all Venmo transactions, "
            "I {sent_received} this {threshold_duration}, have in total?"
        )

        data.answer = received_num_likes_recent
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        venmo_access_token = apis.venmo.access_token_from(main_user)

        threshold_datetime = (
            DateTime.today().start_of(public_data.threshold_duration).to_date_string()
        )

        if public_data.sent_received == "sent or received":


            transactions = find_all_from_pages(
                apis.venmo.show_transactions,
                min_like_count=1,
                min_created_at=threshold_datetime,
                access_token=venmo_access_token,
            )

        if public_data.sent_received == "sent":


            transactions = find_all_from_pages(
                apis.venmo.show_transactions,
                min_like_count=1,
                direction="sent",
                min_created_at=threshold_datetime,
                access_token=venmo_access_token,
            )

        if public_data.sent_received == "received":


            transactions = find_all_from_pages(
                apis.venmo.show_transactions,
                min_like_count=1,
                direction="received",
                min_created_at=threshold_datetime,
                access_token=venmo_access_token,
            )

        total_likes = sum_of(transactions, "like_count")

        return total_likes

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


        test.case(models.changed_model_names(), "is_falsy")
