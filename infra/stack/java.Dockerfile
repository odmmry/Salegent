FROM eclipse-temurin:21-jre
ARG MODULE
WORKDIR /srv
COPY backend/salegent-${MODULE}/target/salegent-${MODULE}-*.jar service.jar
COPY samples/catalog-v1/ samples/catalog-v1/
USER 10001
ENTRYPOINT ["java", "-Xmx240m", "-jar", "service.jar"]
