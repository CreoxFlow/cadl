// CADL v16.0.0 Flagship Showcase — Unreal Engine 5 Swarm Actor
// Drives 100,000 UInstancedStaticMeshComponent instances from CADL soa_pool<Boid>
// with live PIE DLL hot-reload and hold-to-rewind ('R' key).
#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "CadlSimulationComponent.h"
#include "CadlSwarmActor.generated.h"

UCLASS()
class ACadlSwarmActor : public AActor
{
    GENERATED_BODY()

public:
    ACadlSwarmActor();

    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category="CADL|Swarm")
    UInstancedStaticMeshComponent* SwarmISM;

    UPROPERTY(VisibleAnywhere, BlueprintReadOnly, Category="CADL|Swarm")
    UCadlSimulationComponent* CadlSim;

    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="CADL|Swarm")
    int32 InstanceCount = 100000;

    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="CADL|Swarm")
    float Cohesion = 1.25f;

    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="CADL|Swarm")
    float OrbitRadius = 450.0f;

    UPROPERTY(BlueprintReadOnly, Category="CADL|Swarm")
    float LastChecksum = 0.0f;

    virtual void BeginPlay() override;
    virtual void Tick(float DeltaTime) override;

private:
    float ElapsedTime = 0.0f;
    TArray<FTransform> InstanceTransforms;
};
