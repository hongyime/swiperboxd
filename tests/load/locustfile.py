from locust import HttpUser, between, task


class SwiperboxdUser(HttpUser):
    wait_time = between(0.2, 0.5)

    @task(3)
    def health(self):
        self.client.get("/health")

    @task(3)
    def catalog(self):
        self.client.get("/lists/catalog")

    @task(2)
    def discovery_deck(self):
        self.client.get("/discovery/deck", params={"user_id": "load-user"})

    @task(1)
    def profiles(self):
        self.client.get("/discovery/profiles")
